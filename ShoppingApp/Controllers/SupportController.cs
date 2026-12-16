using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Identity;
using Microsoft.AspNetCore.Mvc;
using ShoppingApp.Data;
using ShoppingApp.Models;
using ShoppingApp.Services;
using ShoppingApp.ViewModels;

namespace ShoppingApp.Controllers
{
    [Authorize]
    public class SupportController : Controller
    {
        private readonly ISupportTicketService _tickets;
        private readonly IOrderService _orders;
        private readonly UserManager<ApplicationUser> _userManager;

        public SupportController(ISupportTicketService tickets, IOrderService orders, UserManager<ApplicationUser> userManager)
        {
            _tickets = tickets;
            _orders = orders;
            _userManager = userManager;
        }

        private string UserId => _userManager.GetUserId(User)!;

        [HttpGet]
        public async Task<IActionResult> Index()
        {
            return View(await _tickets.GetTicketsAsync(UserId));
        }

        [HttpGet]
        public async Task<IActionResult> Create(int? orderId)
        {
            return View(new SupportTicketViewModel
            {
                OrderId = orderId,
                IdempotencyKey = Guid.NewGuid().ToString("N"),
                Orders = await RecentOrdersAsync(),
            });
        }

        [HttpPost]
        [ValidateAntiForgeryToken]
        public async Task<IActionResult> Create(SupportTicketViewModel model)
        {
            var result = await _tickets.CreateTicketAsync(UserId, model.Subject, model.Description, model.OrderId,
                TicketPriority.Normal, ActionSource.Customer, model.IdempotencyKey);
            if (result.Succeeded)
            {
                TempData["Message"] = $"Ticket #{result.Ticket!.Id} created. We'll get back to you within one business day.";
                return RedirectToAction(nameof(Index));
            }

            ModelState.AddModelError("", result.Error switch
            {
                CreateTicketError.MissingSubject => "Please enter a subject.",
                CreateTicketError.MissingDescription => "Please describe the problem.",
                CreateTicketError.OrderNotFound => "That order was not found.",
                _ => "The ticket could not be created.",
            });
            model.Orders = await RecentOrdersAsync();
            return View(model);
        }

        private async Task<List<Order>> RecentOrdersAsync() =>
            (await _orders.GetOrdersAsync(UserId, page: 1, pageSize: 20)).ToList();
    }
}
