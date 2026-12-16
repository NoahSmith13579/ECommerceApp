using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Options;
using ShoppingApp.Data;
using ShoppingApp.Models;

namespace ShoppingApp.Services
{
    public enum RefundError
    {
        None,
        OrderNotFound,
        InvalidAmount,
        /// <summary>The amount is more than what is left after earlier refunds.</summary>
        ExceedsRefundable,
        ReturnNotFound,
        MissingReason,
        /// <summary>The idempotency key was already used on this order for a different request.</summary>
        IdempotencyKeyReused,
        /// <summary>The return already has a refund that was not rejected (whatever key it was sent with).</summary>
        ReturnAlreadyRefunded,
        /// <summary>A refund for a return cannot be more than the price of the items returned.</summary>
        ExceedsReturnValue,
    }

    /// <param name="Replayed">True when an earlier call with the same idempotency key created the refund.</param>
    public record RefundResult(Refund? Refund, decimal RefundableBefore, RefundError Error, bool Replayed = false)
    {
        public bool Succeeded => Error == RefundError.None;
    }

    /// <summary>
    /// Money back to the customer. Scoped to a user id. Refunds up to
    /// <see cref="ShopPolicy.RefundAutoApproveLimit"/> are issued at once; larger ones wait for staff.
    /// </summary>
    public interface IRefundService
    {
        /// <summary>The most that can still be refunded on the order, or null if it is not the user's.</summary>
        Task<decimal?> GetRefundableAmountAsync(string userId, int orderId);

        /// <summary>
        /// With an idempotency key (unique per order), repeating the call returns the first refund.
        /// Independently of keys, an order is never refunded past its total and a return is refunded at most once,
        /// up to the price of its items; the order's version token makes these checks hold under concurrent calls.
        /// </summary>
        Task<RefundResult> RequestRefundAsync(string userId, int orderId, decimal amount, string reason,
            ActionSource source, int? returnRequestId = null, string? idempotencyKey = null);
    }

    public class RefundService : IRefundService
    {
        private readonly ApplicationDbContext _context;
        private readonly TimeProvider _clock;
        private readonly ShopPolicy _policy;

        public RefundService(ApplicationDbContext context, TimeProvider clock, IOptions<ShopPolicy> policy)
        {
            _context = context;
            _clock = clock;
            _policy = policy.Value;
        }

        /// <summary>Order total minus every refund that was not rejected. Needs Refunds loaded.</summary>
        public static decimal RefundableAmount(Order order) =>
            Math.Max(0m, order.TotalPrice - order.Refunds.Where(r => r.Status != RefundStatus.Rejected).Sum(r => r.Amount));

        public async Task<decimal?> GetRefundableAmountAsync(string userId, int orderId)
        {
            var order = await LoadOrderAsync(userId, orderId);
            return order == null ? null : RefundableAmount(order);
        }

        public Task<RefundResult> RequestRefundAsync(string userId, int orderId, decimal amount, string reason,
            ActionSource source, int? returnRequestId = null, string? idempotencyKey = null)
        {
            var key = Idempotency.Normalize(idempotencyKey);
            var fingerprint = Idempotency.Fingerprint(nameof(RequestRefundAsync), amount, reason?.Trim(), returnRequestId);
            return DbRetry.ExecuteAsync(_context,
                () => RequestRefundOnceAsync(userId, orderId, amount, reason ?? "", source, returnRequestId, key, fingerprint));
        }

        private async Task<RefundResult> RequestRefundOnceAsync(string userId, int orderId, decimal amount, string reason,
            ActionSource source, int? returnRequestId, string? key, string fingerprint)
        {
            var order = await LoadOrderAsync(userId, orderId);
            if (order == null)
            {
                return new RefundResult(null, 0m, RefundError.OrderNotFound);
            }

            var refundable = RefundableAmount(order);
            if (key != null)
            {
                var previous = order.Refunds.FirstOrDefault(r => r.IdempotencyKey == key);
                if (previous != null)
                {
                    return previous.RequestFingerprint == fingerprint
                        ? new RefundResult(previous, refundable + (previous.Status == RefundStatus.Rejected ? 0 : previous.Amount), RefundError.None, Replayed: true)
                        : new RefundResult(null, refundable, RefundError.IdempotencyKeyReused);
                }
            }
            if (string.IsNullOrWhiteSpace(reason))
            {
                return new RefundResult(null, refundable, RefundError.MissingReason);
            }
            if (amount <= 0 || decimal.Round(amount, 2) != amount)
            {
                return new RefundResult(null, refundable, RefundError.InvalidAmount);
            }
            if (amount > refundable)
            {
                return new RefundResult(null, refundable, RefundError.ExceedsRefundable);
            }

            ReturnRequest? returnRequest = null;
            if (returnRequestId != null)
            {
                returnRequest = order.ReturnRequests.FirstOrDefault(r => r.Id == returnRequestId);
                if (returnRequest == null)
                {
                    return new RefundResult(null, refundable, RefundError.ReturnNotFound);
                }
                if (order.Refunds.Any(r => r.ReturnRequestId == returnRequest.Id && r.Status != RefundStatus.Rejected))
                {
                    return new RefundResult(null, refundable, RefundError.ReturnAlreadyRefunded);
                }
                if (amount > ReturnValue(order, returnRequest))
                {
                    return new RefundResult(null, refundable, RefundError.ExceedsReturnValue);
                }
            }

            var now = _clock.GetUtcNow().UtcDateTime;
            var refund = new Refund
            {
                Amount = amount,
                Reason = reason.Trim(),
                Source = source,
                CreatedAt = now,
                ReturnRequestId = returnRequestId,
                IdempotencyKey = key,
                RequestFingerprint = key == null ? null : fingerprint,
                Status = amount <= _policy.RefundAutoApproveLimit ? RefundStatus.Issued : RefundStatus.PendingApproval,
            };
            order.Refunds.Add(refund);
            order.Touch();

            if (returnRequest != null && refund.Status == RefundStatus.Issued)
            {
                returnRequest.Status = ReturnStatus.Refunded;
                returnRequest.ResolvedAt = now;
            }

            await _context.SaveChangesAsync();
            return new RefundResult(refund, refundable, RefundError.None);
        }

        /// <summary>What the returned items cost on this order.</summary>
        public static decimal ReturnValue(Order order, ReturnRequest returnRequest) =>
            returnRequest.Items.Sum(i => i.Quantity * order.OrderItems.Single(oi => oi.Id == i.OrderItemId).UnitPrice);

        private Task<Order?> LoadOrderAsync(string userId, int orderId) =>
            _context.Orders
                .Include(o => o.OrderItems)
                .Include(o => o.Refunds)
                .Include(o => o.ReturnRequests).ThenInclude(r => r.Items)
                .AsSplitQuery()
                .FirstOrDefaultAsync(o => o.Id == orderId && o.UserId == userId);
    }
}
