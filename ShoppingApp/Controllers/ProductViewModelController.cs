using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Identity;
using Microsoft.AspNetCore.Mvc;
using Microsoft.AspNetCore.Mvc.Rendering;
using ShoppingApp.Data;
using ShoppingApp.Services;
using ShoppingApp.ViewModels;

namespace ShoppingApp.Controllers
{
    [Authorize]
    public class ProductViewModelController : Controller
    {
        private const int PageSize = 6;

        private readonly ICatalogService _catalogService;
        private readonly IShoppingCartService _shoppingCartService;
        private readonly UserManager<ApplicationUser> _userManager;

        public ProductViewModelController(ICatalogService catalogService,
            IShoppingCartService shoppingCartService,
            UserManager<ApplicationUser> userManager)
        {
            _catalogService = catalogService;
            _shoppingCartService = shoppingCartService;
            _userManager = userManager;
        }

        private string UserId => _userManager.GetUserId(User)!;

        /// <summary>
        /// Product catalog filtered by name and/or category
        /// </summary>
        [HttpGet]
        public async Task<IActionResult> Index(string? searchString, int? categoryId, int? page)
        {
            var cart = await _shoppingCartService.GetShoppingCartAsync(UserId);
            var products = await _catalogService.SearchProductsAsync(searchString, categoryId, page ?? 1, PageSize);
            var categories = await _catalogService.GetCategoriesAsync();

            ViewData["CategorySelectList"] = new SelectList(categories, "Id", "Name", categoryId);
            ViewBag.SearchString = searchString;
            ViewBag.CategoryId = categoryId;
            ViewBag.PageSize = PageSize;
            ViewBag.Page = products.CurrentPage;
            ViewBag.TotalPages = products.TotalPages;
            ViewBag.HasNext = products.HasNext;
            ViewBag.HasPrevious = products.HasPrevious;

            var model = new ProductViewModel
            {
                Products = products,
                Categories = categories,
                ShoppingCart = cart,
                CartItems = cart.CartItems,
            };
            return View(model);
        }

        /// <summary>
        /// Adds item to the user's cart
        /// </summary>
        [HttpPost]
        [ValidateAntiForgeryToken]
        public async Task<IActionResult> AddItemToCart(int productId, string? returnUrl)
        {
            await _shoppingCartService.AddItem(UserId, productId);
            return RedirectToLocal(returnUrl);
        }

        /// <summary>
        /// Removes one unit of an item from the user's cart
        /// </summary>
        [HttpPost]
        [ValidateAntiForgeryToken]
        public async Task<IActionResult> RemoveItemFromCart(int productId, string? returnUrl)
        {
            await _shoppingCartService.RemoveItem(UserId, productId);
            return RedirectToLocal(returnUrl);
        }

        /// <summary>Back to the catalog page the user was on (keeps search and paging), never off-site.</summary>
        private IActionResult RedirectToLocal(string? returnUrl) =>
            Url.IsLocalUrl(returnUrl) ? LocalRedirect(returnUrl) : RedirectToAction(nameof(Index));
    }
}