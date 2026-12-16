using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Identity;
using Microsoft.AspNetCore.Mvc;
using Microsoft.Extensions.Options;
using ShoppingApp.Data;
using ShoppingApp.Models;
using ShoppingApp.Services;
using ShoppingApp.ViewModels;

namespace ShoppingApp.Controllers
{
    [Authorize]
    public class OrderArchiveViewModelController : Controller
    {
        private const int PageSize = 5;

        private readonly IOrderService _orderService;
        private readonly IReturnService _returnService;
        private readonly UserManager<ApplicationUser> _userManager;
        private readonly TimeProvider _clock;
        private readonly ShopPolicy _policy;

        public OrderArchiveViewModelController(IOrderService orderService, IReturnService returnService,
            UserManager<ApplicationUser> userManager, TimeProvider clock, IOptions<ShopPolicy> policy)
        {
            _orderService = orderService;
            _returnService = returnService;
            _userManager = userManager;
            _clock = clock;
            _policy = policy.Value;
        }

        private string UserId => _userManager.GetUserId(User)!;

        /// <summary>
        /// The user's past orders, newest first
        /// </summary>
        [HttpGet]
        public async Task<ActionResult> Index(int? page)
        {
            var orders = await _orderService.GetOrdersAsync(UserId, page ?? 1, PageSize);

            ViewBag.PageSize = PageSize;
            ViewBag.Page = orders.CurrentPage;
            ViewBag.TotalPages = orders.TotalPages;
            ViewBag.HasNext = orders.HasNext;
            ViewBag.HasPrevious = orders.HasPrevious;

            return View(new OrderArchiveViewModel { Orders = orders });
        }

        /// <summary>
        /// One of the user's orders with its timeline, parcels, returns and refunds.
        /// Missing orders and other users' orders redirect to the list.
        /// </summary>
        [HttpGet]
        public async Task<ActionResult> Details(int orderId)
        {
            var order = await _orderService.GetOrderAsync(UserId, orderId);
            var eligibility = await _returnService.GetEligibilityAsync(UserId, orderId);
            if (order == null || eligibility == null)
            {
                return RedirectToAction(nameof(Index));
            }

            var now = _clock.GetUtcNow().UtcDateTime;
            return View(new OrderDetailsViewModel
            {
                Order = order,
                Eligibility = eligibility,
                CanCancel = OrderService.IsCancellable(order),
                RefundableAmount = RefundService.RefundableAmount(order),
                OverdueShipmentIds = order.Shipments.Where(s => _policy.CanReportLost(s, now)).Select(s => s.Id).ToHashSet(),
                Policy = _policy,
            });
        }

        /// <summary>
        /// Cancels an order that has not shipped; idempotent
        /// </summary>
        [HttpPost]
        [ValidateAntiForgeryToken]
        public async Task<ActionResult> Cancel(int orderId)
        {
            var result = await _orderService.CancelOrderAsync(UserId, orderId, ActionSource.Customer);
            TempData["Message"] = result.Error switch
            {
                CancelOrderError.None when result.Refund != null => $"Order cancelled. ${result.Refund.Amount:0.00} has been refunded.",
                CancelOrderError.None => "Order cancelled.",
                CancelOrderError.NotCancellable => "This order has already shipped and can no longer be cancelled.",
                _ => null,
            };
            return result.Error == CancelOrderError.NotFound
                ? RedirectToAction(nameof(Index))
                : RedirectToAction(nameof(Details), new { orderId });
        }

        [HttpGet]
        public async Task<ActionResult> Return(int orderId)
        {
            var eligibility = await _returnService.GetEligibilityAsync(UserId, orderId);
            if (eligibility == null)
            {
                return RedirectToAction(nameof(Index));
            }

            return View(new ReturnRequestViewModel
            {
                OrderId = orderId,
                Eligibility = eligibility,
                IdempotencyKey = Guid.NewGuid().ToString("N"),
                Lines = eligibility.Lines.Select(l => new ReturnLineInput { OrderItemId = l.OrderItemId }).ToList(),
            });
        }

        [HttpPost]
        [ValidateAntiForgeryToken]
        public async Task<ActionResult> Return(ReturnRequestViewModel model)
        {
            var lines = model.Lines.Select(l => new ReturnLineRequest(l.OrderItemId, l.Quantity)).ToList();
            var result = await _returnService.CreateReturnAsync(UserId, model.OrderId, lines, model.Reason, model.Comment,
                ActionSource.Customer, model.IdempotencyKey);

            if (result.Succeeded)
            {
                TempData["Message"] = "Return approved. We've emailed you a prepaid return label.";
                return RedirectToAction(nameof(Details), new { orderId = model.OrderId });
            }
            if (result.Error == CreateReturnError.OrderNotFound)
            {
                return RedirectToAction(nameof(Index));
            }

            ModelState.AddModelError("", result.Error switch
            {
                CreateReturnError.NoItems => "Choose at least one item to return.",
                CreateReturnError.InvalidQuantity => "One of the quantities is more than you can return.",
                CreateReturnError.NotEligible => "One of the items can't be returned for that reason. Check the notes next to each item.",
                _ => "The return could not be created.",
            });
            model.Eligibility = await _returnService.GetEligibilityAsync(UserId, model.OrderId);
            return View(model);
        }
    }
}
