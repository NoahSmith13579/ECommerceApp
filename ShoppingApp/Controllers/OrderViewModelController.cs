using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Identity;
using Microsoft.AspNetCore.Mvc;
using ShoppingApp.Data;
using ShoppingApp.Services;
using ShoppingApp.ViewModels;

namespace ShoppingApp.Controllers
{
    [Authorize]
    public class OrderViewModelController : Controller
    {
        private readonly IShoppingCartService _shoppingCartService;
        private readonly IAddressService _addressService;
        private readonly IOrderService _orderService;
        private readonly UserManager<ApplicationUser> _userManager;

        public OrderViewModelController(IShoppingCartService shoppingCartService,
            IAddressService addressService,
            IOrderService orderService,
            UserManager<ApplicationUser> userManager)
        {
            _shoppingCartService = shoppingCartService;
            _addressService = addressService;
            _orderService = orderService;
            _userManager = userManager;
        }

        private string UserId => _userManager.GetUserId(User)!;

        /// <summary>
        /// Cart and address selection
        /// </summary>
        [HttpGet]
        public async Task<ActionResult> Checkout()
        {
            var cart = await _shoppingCartService.GetShoppingCartAsync(UserId);
            decimal totalPrice = _shoppingCartService.TotalPriceOfCart(cart);

            ViewBag.UserId = UserId;
            ViewBag.TotalPrice = totalPrice;
            var model = new OrderViewModel
            {
                ShoppingCart = cart,
                CartItems = cart.CartItems,
                Addresses = await _addressService.GetAddressesAsync(UserId),
                TotalPrice = totalPrice,
                IdempotencyKey = Guid.NewGuid().ToString("N"),
            };
            return View(model);
        }

        /// <summary>
        /// Places an order for the cart's contents
        /// </summary>
        [HttpPost]
        [ValidateAntiForgeryToken]
        public async Task<ActionResult> Checkout(OrderViewModel ovm)
        {
            if (!ModelState.IsValid)
            {
                return RedirectToAction(nameof(Checkout));
            }

            var result = await _orderService.PlaceOrderAsync(UserId, ovm.AddressId, ovm.IdempotencyKey);
            if (!result.Succeeded)
            {
                return RedirectToAction(nameof(Checkout));
            }

            return View("Success", result.Order);
        }

        [HttpGet]
        public ActionResult Success()
        {
            return View();
        }

        /// <summary>
        /// Increases cartItem's quantity by 1
        /// </summary>
        [HttpPost]
        [ValidateAntiForgeryToken]
        public async Task<ActionResult> IncreaseItem(string cartItemId)
        {
            await _shoppingCartService.ChangeItemQuantityAsync(UserId, cartItemId, +1);
            return RedirectToAction(nameof(Checkout));
        }

        /// <summary>
        /// Decreases cartItem's quantity by 1, removing it at 0
        /// </summary>
        [HttpPost]
        [ValidateAntiForgeryToken]
        public async Task<ActionResult> DecreaseItem(string cartItemId)
        {
            await _shoppingCartService.ChangeItemQuantityAsync(UserId, cartItemId, -1);
            return RedirectToAction(nameof(Checkout));
        }

        /// <summary>
        /// Removes cartItem
        /// </summary>
        [HttpPost]
        [ValidateAntiForgeryToken]
        public async Task<ActionResult> RemoveItem(string cartItemId)
        {
            await _shoppingCartService.RemoveCartItemAsync(UserId, cartItemId);
            return RedirectToAction(nameof(Checkout));
        }
    }
}
