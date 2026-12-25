using System.Net;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.DependencyInjection;
using ShoppingApp.Data.Worlds;
using ShoppingApp.Models;
using ShoppingApp.Services;

namespace ShoppingApp.Tests;

/// <summary>
/// End-to-end checks of the Phase 1 pages and actions: order details, cancel, returns, support
/// tickets, help pages, the demo account and cart CSRF protection.
/// </summary>
public class Phase1HttpTests : IClassFixture<ShoppingAppFactory>
{
    private readonly ShoppingAppFactory _factory;

    public Phase1HttpTests(ShoppingAppFactory factory)
    {
        _factory = factory;
    }

    /// <summary>A fresh user (signed in via X-Test-User) with the demo order history.</summary>
    private async Task<(string Name, string UserId, IReadOnlyDictionary<string, int> Orders)> DemoUserAsync()
    {
        var name = $"d{Guid.NewGuid():N}";
        return await _factory.WithDbAsync(async context =>
        {
            var user = TestDatabase.AddUser(context, name);
            var orders = await DemoCustomerHistory.SeedAsync(context, user.Id, DateTime.UtcNow);
            await context.SaveChangesAsync();
            return (name, user.Id, (IReadOnlyDictionary<string, int>)orders.ToDictionary(kv => kv.Key, kv => kv.Value.Id));
        });
    }

    [Fact]
    public async Task Every_demo_order_details_page_renders()
    {
        var (name, _, orders) = await DemoUserAsync();
        var client = _factory.CreateClientFor(name);

        foreach (var (situation, orderId) in orders)
        {
            var response = await client.GetAsync($"/OrderArchiveViewModel/Details?orderId={orderId}");
            Assert.True(response.StatusCode == HttpStatusCode.OK, $"{situation}: {response.StatusCode}");
        }

        var delayed = await client.GetStringAsync($"/OrderArchiveViewModel/Details?orderId={orders[DemoCustomerHistory.DelayedParcel]}");
        Assert.Contains("Report it lost", delayed);
        var list = await client.GetStringAsync("/OrderArchiveViewModel/Index");
        Assert.Contains("Partially shipped", list);
    }

    [Fact]
    public async Task Customer_can_add_a_second_address_and_ship_an_order_to_it()
    {
        var (name, userId, _) = await DemoUserAsync(); // already has one address
        var client = _factory.CreateClientFor(name);

        var created = await ShoppingAppFactory.PostFormAsync(client, "/Address/Create", new()
        {
            ["Street"] = "2 Second St",
            ["City"] = "Shelbyville",
            ["Country"] = "USA",
            ["ZipCode"] = "54321",
        });

        Assert.Equal(HttpStatusCode.Redirect, created.StatusCode);
        var checkout = await client.GetStringAsync("/OrderViewModel/Checkout");
        Assert.Contains("742 Evergreen Terrace", checkout);
        Assert.Contains("2 Second St", checkout);

        var secondId = await _factory.WithDbAsync(c =>
            c.Addresses.Where(a => a.UserId == userId && a.Street == "2 Second St").Select(a => a.Id).SingleAsync());
        await ShoppingAppFactory.PostFormAsync(client, "/ProductViewModel/AddItemToCart", new() { ["productId"] = "1" });
        var placed = await ShoppingAppFactory.PostFormAsync(client, "/OrderViewModel/Checkout", new()
        {
            ["AddressId"] = secondId.ToString(),
            ["TotalPrice"] = "0",
        });

        Assert.Equal(HttpStatusCode.OK, placed.StatusCode);
        Assert.Equal(1, await _factory.WithDbAsync(c => c.Orders.CountAsync(o => o.UserId == userId && o.AddressId == secondId)));
    }

    [Fact]
    public async Task Customer_can_cancel_a_processing_order_and_double_submit_refunds_once()
    {
        var (name, _, orders) = await DemoUserAsync();
        var client = _factory.CreateClientFor(name);
        var orderId = orders[DemoCustomerHistory.Processing];

        var first = await ShoppingAppFactory.PostFormAsync(client, "/OrderArchiveViewModel/Cancel", new() { ["orderId"] = orderId.ToString() });
        var second = await ShoppingAppFactory.PostFormAsync(client, "/OrderArchiveViewModel/Cancel", new() { ["orderId"] = orderId.ToString() });

        Assert.Equal(HttpStatusCode.Redirect, first.StatusCode);
        Assert.Equal(HttpStatusCode.Redirect, second.StatusCode);
        var (status, refunds) = await _factory.WithDbAsync(async c =>
            ((await c.Orders.SingleAsync(o => o.Id == orderId)).Status, await c.Refunds.CountAsync(r => r.OrderId == orderId)));
        Assert.Equal(OrderStatus.Cancelled, status);
        Assert.Equal(1, refunds);
    }

    [Fact]
    public async Task Customer_can_request_a_return_through_the_form()
    {
        var (name, _, orders) = await DemoUserAsync();
        var client = _factory.CreateClientFor(name);
        var orderId = orders[DemoCustomerHistory.RecentDelivered];
        var shirtLineId = await _factory.WithDbAsync(c => c.OrderItems.Where(i => i.OrderID == orderId && i.ProductName == "T-Shirt").Select(i => i.Id).SingleAsync());

        Assert.Equal(HttpStatusCode.OK, (await client.GetAsync($"/OrderArchiveViewModel/Return?orderId={orderId}")).StatusCode);
        var response = await ShoppingAppFactory.PostFormAsync(client, "/OrderArchiveViewModel/Return", new()
        {
            ["OrderId"] = orderId.ToString(),
            ["Reason"] = nameof(ReturnReason.Damaged),
            ["Comment"] = "Seam split",
            ["IdempotencyKey"] = "form-key-1",
            ["Lines[0].OrderItemId"] = shirtLineId.ToString(),
            ["Lines[0].Quantity"] = "1",
        }, tokenPage: $"/OrderArchiveViewModel/Return?orderId={orderId}");

        Assert.Equal(HttpStatusCode.Redirect, response.StatusCode);
        var request = await _factory.WithDbAsync(c => c.ReturnRequests.Include(r => r.Items).SingleAsync(r => r.IdempotencyKey == "form-key-1"));
        Assert.Equal(ReturnReason.Damaged, request.Reason);
        Assert.Equal(ActionSource.Customer, request.Source);
        Assert.Equal(1, Assert.Single(request.Items).Quantity);
    }

    [Fact]
    public async Task Cannot_cancel_return_or_open_tickets_on_another_users_order()
    {
        var (_, victimId, orders) = await DemoUserAsync();
        var attacker = $"a{Guid.NewGuid():N}";
        await _factory.WithDbAsync(c => Task.FromResult(TestDatabase.AddUser(c, attacker)));
        var client = _factory.CreateClientFor(attacker);
        var processing = orders[DemoCustomerHistory.Processing];
        var delivered = orders[DemoCustomerHistory.RecentDelivered];

        await ShoppingAppFactory.PostFormAsync(client, "/OrderArchiveViewModel/Cancel", new() { ["orderId"] = processing.ToString() });
        var returnPage = await client.GetAsync($"/OrderArchiveViewModel/Return?orderId={delivered}");
        await ShoppingAppFactory.PostFormAsync(client, "/OrderArchiveViewModel/Return", new()
        {
            ["OrderId"] = delivered.ToString(),
            ["Reason"] = nameof(ReturnReason.Damaged),
            ["Lines[0].OrderItemId"] = "1",
            ["Lines[0].Quantity"] = "1",
        });
        await ShoppingAppFactory.PostFormAsync(client, "/Support/Create", new()
        {
            ["Subject"] = "Snooping",
            ["Description"] = "Tell me about this order",
            ["OrderId"] = delivered.ToString(),
        });

        Assert.Equal(HttpStatusCode.Redirect, returnPage.StatusCode);
        var (status, returns, tickets) = await _factory.WithDbAsync(async c => (
            (await c.Orders.SingleAsync(o => o.Id == processing)).Status,
            await c.ReturnRequests.CountAsync(r => r.OrderId == delivered),
            await c.SupportTickets.CountAsync(t => t.UserId == $"user-{attacker}")));
        Assert.Equal(OrderStatus.Processing, status);
        Assert.Equal(0, returns);
        Assert.Equal(0, tickets);
    }

    [Fact]
    public async Task Customer_can_open_a_support_ticket_once_per_form()
    {
        var (name, userId, orders) = await DemoUserAsync();
        var client = _factory.CreateClientFor(name);
        var fields = new Dictionary<string, string>
        {
            ["Subject"] = "Camera",
            ["Description"] = "Still not here",
            ["OrderId"] = orders[DemoCustomerHistory.DelayedParcel].ToString(),
            ["IdempotencyKey"] = $"ticket-{name}",
        };

        await ShoppingAppFactory.PostFormAsync(client, "/Support/Create", new(fields));
        await ShoppingAppFactory.PostFormAsync(client, "/Support/Create", new(fields));

        Assert.Equal(1, await _factory.WithDbAsync(c => c.SupportTickets.CountAsync(t => t.UserId == userId && t.Subject == "Camera")));
        Assert.Contains("Camera", await client.GetStringAsync("/Support/Index"));
    }

    [Fact]
    public async Task Cart_changes_require_post_with_antiforgery_token()
    {
        var (name, userId, _) = await DemoUserAsync();
        var client = _factory.CreateClientFor(name);

        var viaGet = await client.GetAsync("/ProductViewModel/AddItemToCart?productId=1");
        var withoutToken = await client.PostAsync("/ProductViewModel/AddItemToCart",
            new FormUrlEncodedContent(new Dictionary<string, string> { ["productId"] = "1" }));

        Assert.Equal(HttpStatusCode.MethodNotAllowed, viaGet.StatusCode);
        Assert.Equal(HttpStatusCode.BadRequest, withoutToken.StatusCode);
        Assert.Equal(0, await _factory.WithDbAsync(c => c.ShoppingCartItems.CountAsync(i => i.ShoppingCart.UserId == userId)));
    }

    [Fact]
    public async Task Help_pages_are_public()
    {
        var client = _factory.CreateClientFor(userName: null);

        Assert.Contains("Returns", await client.GetStringAsync("/Help"));
        Assert.Contains("30 days of delivery", await client.GetStringAsync("/Help/Policy/returns"));
        Assert.Equal(HttpStatusCode.NotFound, (await client.GetAsync("/Help/Policy/nope")).StatusCode);
    }

    [Fact]
    public async Task Try_the_demo_creates_a_seeded_guest_and_is_rate_limited()
    {
        var client = _factory.CreateClientFor(userName: null);
        var before = await _factory.WithDbAsync(c => c.Users.CountAsync(u => u.IsGuest));

        var responses = new List<HttpResponseMessage>();
        for (int i = 0; i <= ShoppingAppFactory.DemoStartsPerHour; i++)
        {
            responses.Add(await ShoppingAppFactory.PostFormAsync(client, "/Demo/Start", new(), tokenPage: "/Identity/Account/Login"));
        }

        Assert.All(responses.Take(ShoppingAppFactory.DemoStartsPerHour), r =>
        {
            Assert.Equal(HttpStatusCode.Redirect, r.StatusCode);
            Assert.Contains(r.Headers.GetValues("Set-Cookie"), c => c.StartsWith(".AspNetCore.Identity.Application"));
        });
        Assert.Equal(HttpStatusCode.TooManyRequests, responses.Last().StatusCode);

        var guests = await _factory.WithDbAsync(c => c.Users.Where(u => u.IsGuest)
            .Select(u => new { u.Email, Orders = c.Orders.Count(o => o.UserId == u.Id) }).ToListAsync());
        Assert.Equal(before + ShoppingAppFactory.DemoStartsPerHour, guests.Count);
        Assert.All(guests, g =>
        {
            Assert.EndsWith("@demo.invalid", g.Email);
            Assert.Equal(9, g.Orders);
        });
    }

    [Fact]
    public async Task Expired_guests_are_deleted_with_all_their_data_and_others_are_kept()
    {
        using var scope = _factory.Services.CreateScope();
        var guests = scope.ServiceProvider.GetRequiredService<IGuestAccountService>();
        var expired = (await guests.CreateGuestAsync()).User;
        var fresh = (await guests.CreateGuestAsync()).User;
        var (regularName, regularId, _) = await DemoUserAsync();

        await _factory.WithDbAsync(c => c.Users.Where(u => u.Id == expired.Id)
            .ExecuteUpdateAsync(s => s.SetProperty(u => u.CreatedAt, DateTime.UtcNow.AddDays(-2))));
        var deleted = await guests.DeleteExpiredGuestsAsync();

        Assert.True(deleted >= 1);
        var remaining = await _factory.WithDbAsync(async c => new
        {
            ExpiredUser = await c.Users.AnyAsync(u => u.Id == expired.Id),
            ExpiredOrders = await c.Orders.CountAsync(o => o.UserId == expired.Id),
            ExpiredTickets = await c.SupportTickets.CountAsync(t => t.UserId == expired.Id),
            ExpiredAddresses = await c.Addresses.CountAsync(a => a.UserId == expired.Id),
            FreshOrders = await c.Orders.CountAsync(o => o.UserId == fresh.Id),
            RegularOrders = await c.Orders.CountAsync(o => o.UserId == regularId),
        });
        Assert.False(remaining.ExpiredUser);
        Assert.Equal(0, remaining.ExpiredOrders);
        Assert.Equal(0, remaining.ExpiredTickets);
        Assert.Equal(0, remaining.ExpiredAddresses);
        Assert.Equal(9, remaining.FreshOrders);
        Assert.Equal(9, remaining.RegularOrders);
    }
}
