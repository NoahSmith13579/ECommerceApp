using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Options;
using ShoppingApp.Data;
using ShoppingApp.Models;

namespace ShoppingApp.Services
{
    /// <summary>Why a line can or cannot be returned.</summary>
    public enum ReturnLineStatus
    {
        Eligible,
        /// <summary>Returnable only if the reason is Damaged or WrongItem.</summary>
        FinalSale,
        NotDelivered,
        WindowExpired,
        FullyReturned,
    }

    public record ReturnLineEligibility(
        int OrderItemId,
        string ProductName,
        string? Category,
        decimal UnitPrice,
        int OrderedQuantity,
        int DeliveredQuantity,
        int AlreadyReturnedQuantity,
        int ReturnableQuantity,
        DateTime? DeliveredAt,
        DateTime? ReturnBy,
        ReturnLineStatus Status)
    {
        public bool IsReturnable(ReturnReason reason) =>
            ReturnableQuantity > 0 &&
            (Status == ReturnLineStatus.Eligible ||
             (Status == ReturnLineStatus.FinalSale && ReturnService.OverridesFinalSale(reason)));
    }

    public record ReturnEligibility(int OrderId, OrderStatus OrderStatus, int ReturnWindowDays, IReadOnlyList<ReturnLineEligibility> Lines)
    {
        public bool AnyReturnable => Lines.Any(l => l.Status is ReturnLineStatus.Eligible or ReturnLineStatus.FinalSale && l.ReturnableQuantity > 0);
    }

    public record ReturnLineRequest(int OrderItemId, int Quantity);

    public enum CreateReturnError
    {
        None,
        OrderNotFound,
        NoItems,
        UnknownItem,
        InvalidQuantity,
        /// <summary>At least one line is not returnable for the given reason; see Eligibility.</summary>
        NotEligible,
        /// <summary>The idempotency key was already used for a different request.</summary>
        IdempotencyKeyReused,
    }

    /// <param name="Replayed">True when an earlier call with the same idempotency key created the return.</param>
    public record CreateReturnResult(ReturnRequest? Return, ReturnEligibility? Eligibility, CreateReturnError Error, bool Replayed = false)
    {
        public bool Succeeded => Error == CreateReturnError.None;
    }

    /// <summary>
    /// Return eligibility and return requests. Scoped to a user id. The rules:
    /// only delivered units, within <see cref="ShopPolicy.ReturnWindowDays"/> of delivery, minus units
    /// already in a non-rejected return; final-sale categories only for Damaged or WrongItem.
    /// Eligible requests are approved immediately; refunds are a separate step (<see cref="IRefundService"/>).
    /// </summary>
    public interface IReturnService
    {
        /// <summary>Null if the order does not exist or is not the user's.</summary>
        Task<ReturnEligibility?> GetEligibilityAsync(string userId, int orderId);

        /// <summary>With an idempotency key, repeating the call returns the first return request.</summary>
        Task<CreateReturnResult> CreateReturnAsync(string userId, int orderId, IReadOnlyList<ReturnLineRequest> lines,
            ReturnReason reason, string? comment, ActionSource source, string? idempotencyKey = null);
    }

    public class ReturnService : IReturnService
    {
        private readonly ApplicationDbContext _context;
        private readonly TimeProvider _clock;
        private readonly ShopPolicy _policy;

        public ReturnService(ApplicationDbContext context, TimeProvider clock, IOptions<ShopPolicy> policy)
        {
            _context = context;
            _clock = clock;
            _policy = policy.Value;
        }

        public static bool OverridesFinalSale(ReturnReason reason) =>
            reason is ReturnReason.Damaged or ReturnReason.WrongItem;

        public async Task<ReturnEligibility?> GetEligibilityAsync(string userId, int orderId)
        {
            var order = await LoadOrderAsync(userId, orderId);
            return order == null ? null : Evaluate(order);
        }

        public Task<CreateReturnResult> CreateReturnAsync(string userId, int orderId, IReadOnlyList<ReturnLineRequest> lines,
            ReturnReason reason, string? comment, ActionSource source, string? idempotencyKey = null)
        {
            var key = Idempotency.Normalize(idempotencyKey);
            var canonicalLines = string.Join(",", lines.Where(l => l.Quantity != 0).OrderBy(l => l.OrderItemId).Select(l => $"{l.OrderItemId}x{l.Quantity}"));
            var fingerprint = Idempotency.Fingerprint(nameof(CreateReturnAsync), orderId, canonicalLines, reason, comment?.Trim());
            return DbRetry.ExecuteAsync(_context,
                () => CreateReturnOnceAsync(userId, orderId, lines, reason, comment, source, key, fingerprint));
        }

        private async Task<CreateReturnResult> CreateReturnOnceAsync(string userId, int orderId, IReadOnlyList<ReturnLineRequest> lines,
            ReturnReason reason, string? comment, ActionSource source, string? key, string fingerprint)
        {
            if (key != null)
            {
                var previous = await _context.ReturnRequests
                    .Include(r => r.Items)
                    .FirstOrDefaultAsync(r => r.UserId == userId && r.IdempotencyKey == key);
                if (previous != null)
                {
                    return previous.RequestFingerprint == fingerprint
                        ? new CreateReturnResult(previous, null, CreateReturnError.None, Replayed: true)
                        : new CreateReturnResult(null, null, CreateReturnError.IdempotencyKeyReused);
                }
            }

            var order = await LoadOrderAsync(userId, orderId);
            if (order == null)
            {
                return new CreateReturnResult(null, null, CreateReturnError.OrderNotFound);
            }

            var eligibility = Evaluate(order);
            var requested = lines.Where(l => l.Quantity != 0).ToList();
            if (requested.Count == 0)
            {
                return new CreateReturnResult(null, eligibility, CreateReturnError.NoItems);
            }

            foreach (var line in requested.GroupBy(l => l.OrderItemId))
            {
                var info = eligibility.Lines.FirstOrDefault(l => l.OrderItemId == line.Key);
                var quantity = line.Sum(l => l.Quantity);
                if (info == null)
                {
                    return new CreateReturnResult(null, eligibility, CreateReturnError.UnknownItem);
                }
                if (line.Any(l => l.Quantity < 0) || quantity > info.ReturnableQuantity && info.ReturnableQuantity > 0)
                {
                    return new CreateReturnResult(null, eligibility, CreateReturnError.InvalidQuantity);
                }
                if (!info.IsReturnable(reason))
                {
                    return new CreateReturnResult(null, eligibility, CreateReturnError.NotEligible);
                }
            }

            var request = new ReturnRequest
            {
                OrderId = order.Id,
                UserId = userId,
                Status = ReturnStatus.Approved,
                Reason = reason,
                Comment = string.IsNullOrWhiteSpace(comment) ? null : comment.Trim(),
                Source = source,
                CreatedAt = _clock.GetUtcNow().UtcDateTime,
                IdempotencyKey = key,
                RequestFingerprint = key == null ? null : fingerprint,
                Items = requested
                    .GroupBy(l => l.OrderItemId)
                    .Select(g => new ReturnItem { OrderItemId = g.Key, Quantity = g.Sum(l => l.Quantity) })
                    .ToList(),
            };
            _context.ReturnRequests.Add(request);
            order.Touch();
            await _context.SaveChangesAsync();

            return new CreateReturnResult(request, eligibility, CreateReturnError.None);
        }

        private ReturnEligibility Evaluate(Order order)
        {
            var now = _clock.GetUtcNow().UtcDateTime;
            var deliveredShipments = order.Shipments.Where(s => s.Status == ShipmentStatus.Delivered && s.DeliveredAt != null).ToList();
            var activeReturns = order.ReturnRequests.Where(r => r.Status is not (ReturnStatus.Rejected or ReturnStatus.Cancelled)).ToList();

            var lines = order.OrderItems.OrderBy(i => i.Id).Select(item =>
            {
                var deliveries = deliveredShipments
                    .SelectMany(s => s.Items.Where(si => si.OrderItemId == item.Id).Select(si => (s.DeliveredAt!.Value, si.Quantity)))
                    .ToList();
                int delivered = deliveries.Sum(d => d.Quantity);
                // The latest delivery of the line starts the window: the most generous reading for the customer.
                DateTime? deliveredAt = deliveries.Count > 0 ? deliveries.Max(d => d.Item1) : null;
                DateTime? returnBy = deliveredAt?.AddDays(_policy.ReturnWindowDays);
                int returned = activeReturns.SelectMany(r => r.Items).Where(ri => ri.OrderItemId == item.Id).Sum(ri => ri.Quantity);
                int returnable = Math.Max(0, delivered - returned);
                string? category = item.Product?.Category?.Name;

                ReturnLineStatus status;
                if (delivered == 0)
                    status = ReturnLineStatus.NotDelivered;
                else if (returnable == 0)
                    status = ReturnLineStatus.FullyReturned;
                else if (now > returnBy)
                    status = ReturnLineStatus.WindowExpired;
                else if (category != null && _policy.FinalSaleCategories.Contains(category, StringComparer.OrdinalIgnoreCase))
                    status = ReturnLineStatus.FinalSale;
                else
                    status = ReturnLineStatus.Eligible;

                return new ReturnLineEligibility(item.Id, item.ProductName, category, item.UnitPrice, item.Quantity,
                    delivered, returned, status == ReturnLineStatus.WindowExpired ? 0 : returnable, deliveredAt, returnBy, status);
            }).ToList();

            return new ReturnEligibility(order.Id, order.Status, _policy.ReturnWindowDays, lines);
        }

        private Task<Order?> LoadOrderAsync(string userId, int orderId) =>
            _context.Orders
                .Where(o => o.Id == orderId && o.UserId == userId)
                .Include(o => o.OrderItems).ThenInclude(i => i.Product).ThenInclude(p => p.Category)
                .Include(o => o.Shipments).ThenInclude(s => s.Items)
                .Include(o => o.ReturnRequests).ThenInclude(r => r.Items)
                .AsSplitQuery()
                .FirstOrDefaultAsync();
    }
}
