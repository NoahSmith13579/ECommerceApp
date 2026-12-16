using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Options;
using ShoppingApp.Data;
using ShoppingApp.Helper;
using ShoppingApp.Models;

namespace ShoppingApp.Services
{
    public enum PlaceOrderError
    {
        None,
        EmptyCart,
        InvalidAddress,
        /// <summary>The idempotency key was already used for a different request.</summary>
        IdempotencyKeyReused,
    }

    /// <param name="Replayed">True when an earlier call with the same idempotency key created the order.</param>
    public record PlaceOrderResult(Order? Order, PlaceOrderError Error, bool Replayed = false)
    {
        public bool Succeeded => Error == PlaceOrderError.None;
    }

    public enum CancelOrderError
    {
        None,
        NotFound,
        /// <summary>Already shipped, delivered or cancelled.</summary>
        NotCancellable,
    }

    /// <param name="AlreadyCancelled">True when the order was cancelled before this call (cancelling is idempotent).</param>
    public record CancelOrderResult(Order? Order, Refund? Refund, CancelOrderError Error, bool AlreadyCancelled = false)
    {
        public bool Succeeded => Error == CancelOrderError.None;
    }

    /// <summary>
    /// Order queries, checkout and cancellation. Every method is scoped to a user id: orders and
    /// addresses that belong to someone else behave as if they do not exist.
    /// </summary>
    public interface IOrderService
    {
        Task<PagedList<Order>> GetOrdersAsync(string userId, int page, int pageSize);

        /// <summary>
        /// Returns the order with items, address, status history, shipments (items and events),
        /// returns and refunds; or null if it does not exist or is not the user's.
        /// </summary>
        Task<Order?> GetOrderAsync(string userId, int orderId);

        /// <summary>
        /// Turns the user's cart into an order shipped to one of the user's addresses, then empties the cart.
        /// With an idempotency key, repeating the call returns the first order instead of placing another.
        /// </summary>
        Task<PlaceOrderResult> PlaceOrderAsync(string userId, int addressId, string? idempotencyKey = null);

        /// <summary>
        /// Cancels an order that has not shipped yet and refunds it in full. Cancellation refunds
        /// are always issued immediately, whatever the auto-approve limit. Idempotent: cancelling an
        /// already-cancelled order succeeds with AlreadyCancelled and returns the original refund.
        /// </summary>
        Task<CancelOrderResult> CancelOrderAsync(string userId, int orderId, ActionSource source, string? note = null);
    }

    public class OrderService : IOrderService
    {
        public const string CancellationRefundReason = "Order cancelled before shipping";

        private static readonly OrderStatus[] CancellableStatuses = { OrderStatus.Placed, OrderStatus.Processing };

        private readonly ApplicationDbContext _context;
        private readonly IShoppingCartService _cartService;
        private readonly IFulfillmentSimulator _fulfillment;
        private readonly TimeProvider _clock;
        private readonly FulfillmentSimulationOptions _simulation;

        public OrderService(ApplicationDbContext context,
            IShoppingCartService cartService,
            IFulfillmentSimulator fulfillment,
            TimeProvider clock,
            IOptions<FulfillmentSimulationOptions> simulation)
        {
            _context = context;
            _cartService = cartService;
            _fulfillment = fulfillment;
            _clock = clock;
            _simulation = simulation.Value;
        }

        public static bool IsCancellable(Order order) => CancellableStatuses.Contains(order.Status);

        public async Task<PagedList<Order>> GetOrdersAsync(string userId, int page, int pageSize)
        {
            await _fulfillment.AdvanceAsync(userId);

            var query = _context.Orders
                .Where(o => o.UserId == userId)
                .OrderByDescending(o => o.OrderDate)
                .ThenByDescending(o => o.Id)
                .Include(o => o.OrderItems)
                .AsSplitQuery();

            return await PagedList<Order>.ToPagedListAsync(query, page, pageSize);
        }

        public async Task<Order?> GetOrderAsync(string userId, int orderId)
        {
            await _fulfillment.AdvanceAsync(userId);

            return await _context.Orders
                .Where(o => o.Id == orderId && o.UserId == userId)
                .Include(o => o.OrderItems).ThenInclude(i => i.Product).ThenInclude(p => p.Category)
                .Include(o => o.Address)
                .Include(o => o.StatusHistory)
                .Include(o => o.Shipments).ThenInclude(s => s.Items)
                .Include(o => o.Shipments).ThenInclude(s => s.Events)
                .Include(o => o.ReturnRequests).ThenInclude(r => r.Items)
                .Include(o => o.Refunds)
                .AsSplitQuery()
                .FirstOrDefaultAsync();
        }

        public Task<PlaceOrderResult> PlaceOrderAsync(string userId, int addressId, string? idempotencyKey = null)
        {
            var key = Idempotency.Normalize(idempotencyKey);
            var fingerprint = Idempotency.Fingerprint(nameof(PlaceOrderAsync), addressId);
            return DbRetry.ExecuteAsync(_context, () => PlaceOrderOnceAsync(userId, addressId, key, fingerprint));
        }

        private async Task<PlaceOrderResult> PlaceOrderOnceAsync(string userId, int addressId, string? key, string fingerprint)
        {
            if (key != null)
            {
                var previous = await _context.Orders
                    .Include(o => o.OrderItems)
                    .FirstOrDefaultAsync(o => o.UserId == userId && o.IdempotencyKey == key);
                if (previous != null)
                {
                    return previous.RequestFingerprint == fingerprint
                        ? new PlaceOrderResult(previous, PlaceOrderError.None, Replayed: true)
                        : new PlaceOrderResult(null, PlaceOrderError.IdempotencyKeyReused);
                }
            }

            var addressIsUsers = await _context.Addresses
                .AnyAsync(a => a.Id == addressId && a.UserId == userId);
            if (!addressIsUsers)
            {
                return new PlaceOrderResult(null, PlaceOrderError.InvalidAddress);
            }

            var cart = await _cartService.GetShoppingCartAsync(userId);
            var cartItems = cart.CartItems.ToList();
            if (cartItems.Count == 0)
            {
                return new PlaceOrderResult(null, PlaceOrderError.EmptyCart);
            }

            var now = _clock.GetUtcNow().UtcDateTime;
            var order = new Order
            {
                UserId = userId,
                AddressId = addressId,
                OrderDate = now,
                TotalPrice = _cartService.TotalPriceOfCart(cart),
                Status = OrderStatus.Placed,
                SimulateFulfillment = _simulation.Enabled,
                IdempotencyKey = key,
                RequestFingerprint = key == null ? null : fingerprint,
                StatusHistory = { new OrderStatusEvent { Status = OrderStatus.Placed, OccurredAt = now, Note = "Order placed" } },
                OrderItems = cartItems.Select(item => new OrderItem
                {
                    ProductID = item.ProductId,
                    UserID = userId,
                    ProductName = item.Name,
                    Quantity = item.Quantity,
                    ImgUrl = item.ImgUrl,
                    UnitPrice = item.UnitPrice,
                }).ToList(),
            };

            // One SaveChanges: the order, its items and the emptied cart commit together.
            _context.Orders.Add(order);
            _context.ShoppingCartItems.RemoveRange(cartItems);
            await _context.SaveChangesAsync();

            return new PlaceOrderResult(order, PlaceOrderError.None);
        }

        public async Task<CancelOrderResult> CancelOrderAsync(string userId, int orderId, ActionSource source, string? note = null)
        {
            await _fulfillment.AdvanceAsync(userId);
            // Retried if the simulator (or a duplicate request) changes the order's status mid-way;
            // the retry re-reads the status, so a just-shipped order correctly becomes NotCancellable.
            return await DbRetry.ExecuteAsync(_context, () => CancelOrderOnceAsync(userId, orderId, source, note));
        }

        private async Task<CancelOrderResult> CancelOrderOnceAsync(string userId, int orderId, ActionSource source, string? note)
        {
            var order = await _context.Orders
                .Include(o => o.Refunds)
                .FirstOrDefaultAsync(o => o.Id == orderId && o.UserId == userId);
            if (order == null)
            {
                return new CancelOrderResult(null, null, CancelOrderError.NotFound);
            }
            if (order.Status == OrderStatus.Cancelled)
            {
                var original = order.Refunds.FirstOrDefault(r => r.Reason == CancellationRefundReason);
                return new CancelOrderResult(order, original, CancelOrderError.None, AlreadyCancelled: true);
            }
            if (!IsCancellable(order))
            {
                return new CancelOrderResult(order, null, CancelOrderError.NotCancellable);
            }

            var now = _clock.GetUtcNow().UtcDateTime;
            order.Touch();
            order.Status = OrderStatus.Cancelled;
            order.StatusHistory.Add(new OrderStatusEvent
            {
                Status = OrderStatus.Cancelled,
                OccurredAt = now,
                Note = string.IsNullOrWhiteSpace(note) ? $"Cancelled by {source.ToString().ToLowerInvariant()}" : note,
            });

            Refund? refund = null;
            var refundable = RefundService.RefundableAmount(order);
            if (refundable > 0)
            {
                refund = new Refund
                {
                    Amount = refundable,
                    Status = RefundStatus.Issued,
                    Reason = CancellationRefundReason,
                    Source = source,
                    CreatedAt = now,
                };
                order.Refunds.Add(refund);
            }

            await _context.SaveChangesAsync();
            return new CancelOrderResult(order, refund, CancelOrderError.None);
        }
    }
}
