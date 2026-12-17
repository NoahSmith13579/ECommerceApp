using System.Net;
using System.Net.Http.Json;
using System.Security.Claims;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Options;
using Microsoft.Extensions.Time.Testing;
using Microsoft.IdentityModel.JsonWebTokens;
using Microsoft.IdentityModel.Tokens;
using ShoppingApp.Data.Worlds;
using ShoppingApp.Models;
using ShoppingApp.Services;

namespace ShoppingApp.Tests;

/// <summary>
/// End-to-end checks that one signed-in user cannot read or change another user's data,
/// and that missing records do not crash the app.
/// </summary>
public class AuthorizationTests : IClassFixture<ShoppingAppFactory>
{
    private readonly ShoppingAppFactory _factory;

    public AuthorizationTests(ShoppingAppFactory factory)
    {
        _factory = factory;
    }

    /// <summary>Creates two fresh users; the second has an address, a cart line and a placed order.</summary>
    private async Task<(string Attacker, string Victim, int VictimAddressId, string VictimCartItemId, int VictimOrderId)> ArrangeTwoUsersAsync()
    {
        var attacker = $"a{Guid.NewGuid():N}";
        var victim = $"v{Guid.NewGuid():N}";

        return await _factory.WithDbAsync(async context =>
        {
            TestDatabase.AddUser(context, attacker);
            var victimUser = TestDatabase.AddUser(context, victim);
            var address = TestDatabase.AddAddress(context, victimUser.Id, street: "1 Victim St");

            var cart = new ShoppingCartService(context);
            var products = await context.Products.OrderBy(p => p.Id).Take(2).ToListAsync();
            await cart.AddItem(victimUser.Id, products[0].Id);
            var order = (await new TestServices().Orders(context).PlaceOrderAsync(victimUser.Id, address.Id)).Order!;

            await cart.AddItem(victimUser.Id, products[1].Id);
            var cartItemId = (await cart.GetShoppingCartAsync(victimUser.Id)).CartItems.Single().CartItemId;

            return (attacker, victim, address.Id, cartItemId, order.Id);
        });
    }

    [Fact]
    public async Task App_starts_on_sqlite_and_seeds_catalog()
    {
        var count = await _factory.WithDbAsync(context => context.Products.CountAsync());
        Assert.Equal(14, count);
    }

    [Fact]
    public async Task Anonymous_users_are_challenged_on_protected_pages()
    {
        var client = _factory.CreateClientFor(userName: null);

        var response = await client.GetAsync("/OrderArchiveViewModel/Index");

        Assert.Equal(HttpStatusCode.Unauthorized, response.StatusCode);
    }

    [Fact]
    public async Task Order_details_for_missing_order_redirects_instead_of_crashing()
    {
        var (attacker, _, _, _, _) = await ArrangeTwoUsersAsync();
        var client = _factory.CreateClientFor(attacker);

        var response = await client.GetAsync("/OrderArchiveViewModel/Details?orderId=999999");

        Assert.Equal(HttpStatusCode.Redirect, response.StatusCode);
    }

    [Fact]
    public async Task Order_details_of_another_user_are_not_shown()
    {
        var (attacker, victim, _, _, victimOrderId) = await ArrangeTwoUsersAsync();

        var asAttacker = await _factory.CreateClientFor(attacker).GetAsync($"/OrderArchiveViewModel/Details?orderId={victimOrderId}");
        var asVictim = await _factory.CreateClientFor(victim).GetAsync($"/OrderArchiveViewModel/Details?orderId={victimOrderId}");

        Assert.Equal(HttpStatusCode.Redirect, asAttacker.StatusCode);
        Assert.Equal(HttpStatusCode.OK, asVictim.StatusCode);
    }

    [Theory]
    [InlineData("IncreaseItem")]
    [InlineData("DecreaseItem")]
    [InlineData("RemoveItem")]
    public async Task Cannot_modify_another_users_cart_item(string action)
    {
        var (attacker, _, _, victimCartItemId, _) = await ArrangeTwoUsersAsync();
        var client = _factory.CreateClientFor(attacker);

        var response = await ShoppingAppFactory.PostFormAsync(client, $"/OrderViewModel/{action}",
            new() { ["cartItemId"] = victimCartItemId });
        Assert.Equal(HttpStatusCode.Redirect, response.StatusCode);

        var item = await _factory.WithDbAsync(context =>
            context.ShoppingCartItems.AsNoTracking().SingleOrDefaultAsync(i => i.CartItemId == victimCartItemId));
        Assert.NotNull(item);
        Assert.Equal(1, item!.Quantity);
    }

    [Fact]
    public async Task Cannot_view_another_users_address_edit_form()
    {
        var (attacker, _, victimAddressId, _, _) = await ArrangeTwoUsersAsync();

        var response = await _factory.CreateClientFor(attacker).GetAsync($"/Address/Edit?addressId={victimAddressId}");

        Assert.Equal(HttpStatusCode.NotFound, response.StatusCode);
    }

    [Fact]
    public async Task Cannot_overwrite_another_users_address()
    {
        var (attacker, _, victimAddressId, _, _) = await ArrangeTwoUsersAsync();
        var client = _factory.CreateClientFor(attacker);
        var token = await ShoppingAppFactory.GetAntiforgeryTokenAsync(client, "/Address/Create");

        var response = await client.PostAsync("/Address/Edit", new FormUrlEncodedContent(new Dictionary<string, string>
        {
            ["__RequestVerificationToken"] = token,
            ["Id"] = victimAddressId.ToString(),
            ["Street"] = "Hijacked",
            ["City"] = "Nowhere",
            ["Country"] = "Nowhere",
            ["ZipCode"] = "00000",
            ["UserId"] = $"user-{attacker}",
        }));

        Assert.Equal(HttpStatusCode.NotFound, response.StatusCode);
        var address = await _factory.WithDbAsync(context =>
            context.Addresses.AsNoTracking().SingleAsync(a => a.Id == victimAddressId));
        Assert.Equal("1 Victim St", address.Street);
        Assert.NotEqual($"user-{attacker}", address.UserId);
    }

    [Fact]
    public async Task Cannot_check_out_to_another_users_address()
    {
        var (attacker, _, victimAddressId, _, _) = await ArrangeTwoUsersAsync();
        var client = _factory.CreateClientFor(attacker);
        await ShoppingAppFactory.PostFormAsync(client, "/ProductViewModel/AddItemToCart", new() { ["productId"] = "1" });
        var token = await ShoppingAppFactory.GetAntiforgeryTokenAsync(client, "/Address/Create");

        var response = await client.PostAsync("/OrderViewModel/Checkout", new FormUrlEncodedContent(new Dictionary<string, string>
        {
            ["__RequestVerificationToken"] = token,
            ["AddressId"] = victimAddressId.ToString(),
            ["TotalPrice"] = "0",
        }));

        Assert.Equal(HttpStatusCode.Redirect, response.StatusCode);
        var attackerOrders = await _factory.WithDbAsync(context =>
            context.Orders.CountAsync(o => o.UserId == $"user-{attacker}"));
        Assert.Equal(0, attackerOrders);
    }

    [Fact]
    public async Task Created_address_belongs_to_signed_in_user_even_if_form_says_otherwise()
    {
        var (attacker, victim, _, _, _) = await ArrangeTwoUsersAsync();
        var client = _factory.CreateClientFor(attacker);
        var token = await ShoppingAppFactory.GetAntiforgeryTokenAsync(client, "/Address/Create");

        await client.PostAsync("/Address/Create", new FormUrlEncodedContent(new Dictionary<string, string>
        {
            ["__RequestVerificationToken"] = token,
            ["Street"] = "9 Planted St",
            ["City"] = "Springfield",
            ["Country"] = "USA",
            ["ZipCode"] = "12345",
            ["UserId"] = $"user-{victim}",
        }));

        var planted = await _factory.WithDbAsync(context =>
            context.Addresses.AsNoTracking().SingleAsync(a => a.Street == "9 Planted St"));
        Assert.Equal($"user-{attacker}", planted.UserId);
    }

    // ---- Agent API (/api/agent/*) ----

    [Fact]
    public async Task Agent_api_rejects_requests_without_a_token()
    {
        var response = await _factory.CreateClientFor(userName: null).GetAsync("/api/agent/orders");

        Assert.Equal(HttpStatusCode.Unauthorized, response.StatusCode);
    }

    [Fact]
    public async Task Agent_api_is_not_authenticated_by_a_browser_sign_in()
    {
        // Cookies must never drive the agent API, or a cross-site page could call it as the user.
        var (name, _, _) = await _factory.CreateDemoUserAsync();

        var response = await _factory.CreateClientFor(name).GetAsync("/api/agent/orders");

        Assert.Equal(HttpStatusCode.Unauthorized, response.StatusCode);
    }

    [Fact]
    public async Task Agent_api_rejects_expired_forged_and_unscoped_tokens()
    {
        var (_, userId, _) = await _factory.CreateDemoUserAsync();
        var appKey = _factory.Services.GetRequiredService<AgentSigningKey>();
        var options = Options.Create(new AgentApiOptions());

        var expired = new AgentTokenService(appKey, new FakeTimeProvider(DateTimeOffset.UtcNow.AddHours(-1)), options).Issue(userId).Token;
        var forged = new AgentTokenService(new AgentSigningKey(null), TimeProvider.System, options).Issue(userId).Token;
        var unscoped = new JsonWebTokenHandler().CreateToken(new SecurityTokenDescriptor
        {
            Issuer = AgentApiOptions.Issuer,
            Audience = AgentApiOptions.Audience,
            Expires = DateTime.UtcNow.AddMinutes(5),
            Subject = new ClaimsIdentity(new[] { new Claim(JwtRegisteredClaimNames.Sub, userId) }),
            SigningCredentials = new SigningCredentials(appKey.Key, SecurityAlgorithms.HmacSha256),
        });

        foreach (var (label, token) in new[] { ("expired", expired), ("forged", forged), ("unscoped", unscoped) })
        {
            var response = await _factory.CreateAgentClientWithToken(token).GetAsync("/api/agent/orders");
            Assert.True(response.StatusCode is HttpStatusCode.Unauthorized or HttpStatusCode.Forbidden, $"{label}: {response.StatusCode}");
        }
    }

    [Fact]
    public async Task Agent_token_handshake_requires_sign_in_and_antiforgery()
    {
        var (name, _, _) = await _factory.CreateDemoUserAsync();

        var anonymous = await _factory.CreateClientFor(userName: null).PostAsync("/api/agent/token", null);
        var withoutAntiforgery = await _factory.CreateClientFor(name).PostAsync("/api/agent/token", null);

        Assert.Equal(HttpStatusCode.Unauthorized, anonymous.StatusCode);
        Assert.Equal(HttpStatusCode.BadRequest, withoutAntiforgery.StatusCode);
    }

    [Fact]
    public async Task Agent_cannot_read_another_users_orders()
    {
        var (_, attackerId, _) = await _factory.CreateDemoUserAsync();
        var (_, _, victimOrders) = await _factory.CreateDemoUserAsync();
        var agent = _factory.CreateAgentClient(attackerId);
        var victimOrder = victimOrders[DemoCustomerHistory.RecentDelivered];

        var list = await agent.GetFromJsonAsync<System.Text.Json.JsonElement>("/api/agent/orders?pageSize=50");
        var detail = await agent.GetAsync($"/api/agent/orders/{victimOrder}");
        var eligibility = await agent.GetAsync($"/api/agent/orders/{victimOrder}/return-eligibility");

        Assert.DoesNotContain(list.GetProperty("orders").EnumerateArray(), o => victimOrders.Values.Contains(o.GetProperty("id").GetInt32()));
        Assert.Equal(HttpStatusCode.NotFound, detail.StatusCode);
        Assert.Equal(HttpStatusCode.NotFound, eligibility.StatusCode);
    }

    [Fact]
    public async Task Agent_cannot_act_on_another_users_orders()
    {
        var (_, attackerId, _) = await _factory.CreateDemoUserAsync();
        var (_, victimId, victimOrders) = await _factory.CreateDemoUserAsync();
        var agent = _factory.CreateAgentClient(attackerId);
        var processing = victimOrders[DemoCustomerHistory.Processing];
        var delivered = victimOrders[DemoCustomerHistory.RecentDelivered];
        var deliveredItem = await _factory.WithDbAsync(c => c.OrderItems.Where(i => i.OrderID == delivered).Select(i => i.Id).FirstAsync());

        async Task<HttpStatusCode> PostAsync(string url, object body)
        {
            var request = new HttpRequestMessage(HttpMethod.Post, url) { Content = JsonContent.Create(body) };
            request.Headers.Add("Idempotency-Key", Guid.NewGuid().ToString("N"));
            return (await agent.SendAsync(request)).StatusCode;
        }

        Assert.Equal(HttpStatusCode.NotFound, await PostAsync($"/api/agent/orders/{processing}/cancel", new { }));
        Assert.Equal(HttpStatusCode.NotFound, await PostAsync($"/api/agent/orders/{delivered}/returns",
            new { items = new[] { new { orderItemId = deliveredItem, quantity = 1 } }, reason = "Damaged" }));
        Assert.Equal(HttpStatusCode.NotFound, await PostAsync($"/api/agent/orders/{delivered}/refunds", new { amount = 1m, reason = "x" }));
        Assert.Equal(HttpStatusCode.NotFound, await PostAsync("/api/agent/tickets",
            new { subject = "s", description = "d", orderId = delivered }));

        var victim = await _factory.WithDbAsync(async c => new
        {
            Status = await c.Orders.Where(o => o.Id == processing).Select(o => o.Status).SingleAsync(),
            Returns = await c.ReturnRequests.CountAsync(r => r.OrderId == delivered),
            Refunds = await c.Refunds.CountAsync(r => r.OrderId == delivered),
            Tickets = await c.SupportTickets.CountAsync(t => t.OrderId == delivered),
        });
        Assert.Equal(OrderStatus.Processing, victim.Status);
        Assert.Equal(0, victim.Returns);
        Assert.Equal(0, victim.Refunds);
        Assert.Equal(0, victim.Tickets);
    }

    [Fact]
    public async Task Agent_tickets_list_shows_only_the_token_users_tickets()
    {
        var (_, attackerId, _) = await _factory.CreateDemoUserAsync();
        var (_, victimId, _) = await _factory.CreateDemoUserAsync();

        var tickets = await _factory.CreateAgentClient(attackerId).GetFromJsonAsync<System.Text.Json.JsonElement>("/api/agent/tickets");

        var victimTicketIds = await _factory.WithDbAsync(c => c.SupportTickets.Where(t => t.UserId == victimId).Select(t => t.Id).ToListAsync());
        Assert.NotEmpty(victimTicketIds);
        Assert.DoesNotContain(tickets.EnumerateArray(), t => victimTicketIds.Contains(t.GetProperty("id").GetInt32()));
    }
}
