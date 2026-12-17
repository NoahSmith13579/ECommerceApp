using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Identity;
using Microsoft.AspNetCore.Mvc;
using Microsoft.AspNetCore.RateLimiting;
using ShoppingApp.Data;
using ShoppingApp.Services;

namespace ShoppingApp.Controllers
{
    [AllowAnonymous]
    public class DemoController : Controller
    {
        private readonly IGuestAccountService _guests;
        private readonly SignInManager<ApplicationUser> _signInManager;

        public DemoController(IGuestAccountService guests, SignInManager<ApplicationUser> signInManager)
        {
            _guests = guests;
            _signInManager = signInManager;
        }

        /// <summary>
        /// Creates a private demo account with a ready-made order history and signs the visitor in.
        /// </summary>
        [HttpPost]
        [ValidateAntiForgeryToken]
        [EnableRateLimiting(DemoOptions.RateLimitPolicy)]
        public async Task<IActionResult> Start()
        {
            var guest = await _guests.CreateGuestAsync();
            await _signInManager.SignInAsync(guest.User, isPersistent: false);
            TempData["Message"] = "You're signed in to a private demo account. It already has some orders to explore, and it's deleted after 24 hours.";
            return RedirectToAction("Index", "OrderArchiveViewModel");
        }
    }
}
