using Microsoft.AspNetCore.Mvc;
using Microsoft.Extensions.Options;
using ShoppingApp.Models;
using ShoppingApp.Services;

namespace ShoppingApp.Api
{
    /// <summary>
    /// Agent tools for the signed-in user's orders. Every call goes through a user-scoped service, so
    /// another user's order is indistinguishable from one that does not exist (404 OrderNotFound).
    /// Actions are recorded with <see cref="ActionSource.Agent"/>.
    /// </summary>
    [Route("api/agent/orders")]
    public class AgentOrdersController : AgentApiControllerBase
    {
        private const int MaxPageSize = 50;

        private readonly IOrderService _orders;
        private readonly IReturnService _returns;
        private readonly IRefundService _refunds;
        private readonly ShopPolicy _policy;
        private readonly TimeProvider _clock;

        public AgentOrdersController(IOrderService orders, IReturnService returns, IRefundService refunds,
            IOptions<ShopPolicy> policy, TimeProvider clock)
        {
            _orders = orders;
            _returns = returns;
            _refunds = refunds;
            _policy = policy.Value;
            _clock = clock;
        }

        /// <summary>The user's orders, newest first.</summary>
        [HttpGet]
        public async Task<ActionResult<OrderListDto>> List(int page = 1, int pageSize = 10)
        {
            pageSize = Math.Clamp(pageSize, 1, MaxPageSize);
            var orders = await _orders.GetOrdersAsync(UserId, page, pageSize);
            return new OrderListDto(orders.CurrentPage, orders.PageSize, orders.TotalCount, orders.TotalPages,
                orders.Select(OrderSummaryDto.From).ToList());
        }

        /// <summary>One order with items, status history, shipments and tracking, returns and refunds.</summary>
        [HttpGet("{orderId:int}")]
        public async Task<IActionResult> Get(int orderId)
        {
            var order = await _orders.GetOrderAsync(UserId, orderId);
            if (order == null)
            {
                return OrderNotFound();
            }
            return Ok(OrderDetailDto.From(order, _policy, _clock.GetUtcNow().UtcDateTime));
        }

        /// <summary>Which lines can be returned, how many units, until when, and why not.</summary>
        [HttpGet("{orderId:int}/return-eligibility")]
        public async Task<IActionResult> ReturnEligibility(int orderId)
        {
            var eligibility = await _returns.GetEligibilityAsync(UserId, orderId);
            return eligibility == null ? OrderNotFound() : Ok(eligibility);
        }

        /// <summary>
        /// Cancels an order that has not shipped and refunds it in full. Idempotent by state: cancelling
        /// a cancelled order succeeds with AlreadyCancelled, so no Idempotency-Key is needed.
        /// </summary>
        [HttpPost("{orderId:int}/cancel")]
        public async Task<IActionResult> Cancel(int orderId, CancelOrderRequest? request)
        {
            var result = await _orders.CancelOrderAsync(UserId, orderId, ActionSource.Agent, request?.Note);
            return result.Error switch
            {
                CancelOrderError.None => Ok(new CancelOrderResponse(result.Order!.Status, result.AlreadyCancelled,
                    result.Refund == null ? null : RefundDto.From(result.Refund))),
                CancelOrderError.NotFound => OrderNotFound(),
                _ => Error(result.Error, $"The order is {result.Order!.Status} and can no longer be cancelled.",
                    new { status = result.Order.Status }),
            };
        }

        /// <summary>Opens a return for some delivered units. Eligible returns are approved at once.</summary>
        [HttpPost("{orderId:int}/returns")]
        public async Task<IActionResult> CreateReturn(int orderId, CreateReturnRequest request)
        {
            if (!TryGetIdempotencyKey(out var key, out var keyError))
            {
                return keyError!;
            }

            var result = await _returns.CreateReturnAsync(UserId, orderId, request.Items, request.Reason!.Value,
                request.Comment, ActionSource.Agent, key);
            return result.Error switch
            {
                CreateReturnError.None => Created(new CreateReturnResponse(ReturnDto.From(result.Return!), result.Replayed), result.Replayed),
                CreateReturnError.OrderNotFound => OrderNotFound(),
                CreateReturnError.IdempotencyKeyReused => KeyReused(),
                CreateReturnError.NoItems => Error(result.Error, "Choose at least one item to return.", result.Eligibility),
                CreateReturnError.UnknownItem => Error(result.Error, "An item is not part of this order.", result.Eligibility),
                CreateReturnError.InvalidQuantity => Error(result.Error, "A quantity is more than can be returned.", result.Eligibility),
                _ => Error(result.Error, "An item cannot be returned for this reason; see details for each line.", result.Eligibility),
            };
        }

        /// <summary>
        /// Refunds money on the order, optionally for one of its returns. Up to the auto-approve limit the
        /// refund is Issued; above it, it is PendingApproval for staff.
        /// </summary>
        [HttpPost("{orderId:int}/refunds")]
        public async Task<IActionResult> Refund(int orderId, RefundRequest request)
        {
            if (!TryGetIdempotencyKey(out var key, out var keyError))
            {
                return keyError!;
            }

            var result = await _refunds.RequestRefundAsync(UserId, orderId, request.Amount!.Value, request.Reason,
                ActionSource.Agent, request.ReturnId, key);
            var refundable = new { refundable = result.RefundableBefore };
            return result.Error switch
            {
                RefundError.None => Created(new RefundResponse(RefundDto.From(result.Refund!), result.RefundableBefore, result.Replayed), result.Replayed),
                RefundError.OrderNotFound => OrderNotFound(),
                RefundError.IdempotencyKeyReused => KeyReused(),
                RefundError.ReturnNotFound => Error(result.Error, "That return is not part of this order."),
                RefundError.MissingReason => Error(result.Error, "Give a reason for the refund."),
                RefundError.InvalidAmount => Error(result.Error, "The amount must be positive with at most two decimals."),
                RefundError.ExceedsRefundable => Error(result.Error, $"At most {result.RefundableBefore:0.00} can still be refunded on this order.", refundable),
                RefundError.ReturnAlreadyRefunded => Error(result.Error, "That return has already been refunded."),
                RefundError.ExceedsReturnValue => Error(result.Error, "A refund for a return cannot be more than the price of the returned items."),
                _ => Error(result.Error, "The refund was refused."),
            };
        }

        private ObjectResult OrderNotFound() =>
            Error(StatusCodes.Status404NotFound, "OrderNotFound", "No order with that number was found on this account.");

        private ObjectResult KeyReused() =>
            Error(StatusCodes.Status409Conflict, "IdempotencyKeyReused",
                "This Idempotency-Key was already used for a different request. Use a new key for a new action.");
    }
}
