using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Identity;
using Microsoft.AspNetCore.Mvc;
using ShoppingApp.Data;
using ShoppingApp.Models;
using ShoppingApp.Services;

namespace ShoppingApp.Controllers
{
    [Authorize]
    public class AddressController : Controller
    {
        private readonly IAddressService _addressService;
        private readonly UserManager<ApplicationUser> _userManager;

        public AddressController(IAddressService addressService, UserManager<ApplicationUser> userManager)
        {
            _addressService = addressService;
            _userManager = userManager;
        }

        private string UserId => _userManager.GetUserId(User)!;

        [HttpGet]
        public IActionResult Create()
        {
            ViewBag.UserId = UserId;
            return View();
        }

        /// <summary>
        /// Creates an address owned by the signed-in user (any posted UserId is ignored)
        /// </summary>
        [HttpPost]
        [ValidateAntiForgeryToken]
        public async Task<IActionResult> Create([Bind("City,Street,Street2,Country,ZipCode")] Address address)
        {
            ModelState.Remove(nameof(Address.UserId));
            if (!ModelState.IsValid)
            {
                ViewBag.UserId = UserId;
                return View(address);
            }

            await _addressService.CreateAddressAsync(UserId, address);
            return RedirectToAction("Checkout", "OrderViewModel");
        }

        [HttpGet]
        public async Task<IActionResult> Edit(int addressId)
        {
            var address = await _addressService.GetAddressAsync(UserId, addressId);
            if (address == null)
            {
                return NotFound();
            }

            ViewBag.UserId = UserId;
            return View(address);
        }

        /// <summary>
        /// Updates one of the signed-in user's addresses; other users' addresses return 404
        /// </summary>
        [HttpPost]
        [ValidateAntiForgeryToken]
        public async Task<IActionResult> Edit([Bind("Id,City,Street,Street2,Country,ZipCode")] Address address)
        {
            ModelState.Remove(nameof(Address.UserId));
            if (!ModelState.IsValid)
            {
                ViewBag.UserId = UserId;
                return View(address);
            }

            if (!await _addressService.UpdateAddressAsync(UserId, address))
            {
                return NotFound();
            }
            return RedirectToAction("Checkout", "OrderViewModel");
        }
    }
}
