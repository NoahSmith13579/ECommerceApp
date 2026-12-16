using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Identity;
using Microsoft.AspNetCore.Mvc;
using ShoppingApp.Data;
using ShoppingApp.Services;
using ShoppingApp.ViewModels;

namespace ShoppingApp.Controllers
{
    [Authorize]
    public class OrderArchiveViewModelController : Controller
    {
        private const int PageSize = 5;

        private readonly IOrderService _orderService;
        private readonly UserManager<ApplicationUser> _userManager;

        public OrderArchiveViewModelController(IOrderService orderService, UserManager<ApplicationUser> userManager)
        {
            _orderService = orderService;
            _userManager = userManager;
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
        /// One of the user's orders. Missing orders and other users' orders redirect to the list.
        /// </summary>
        [HttpGet]
        public async Task<ActionResult> Details(int orderId)
        {
            var order = await _orderService.GetOrderAsync(UserId, orderId);
            if (order == null)
            {
                return RedirectToAction(nameof(Index));
            }
            return View(order);
        }
    }
}
