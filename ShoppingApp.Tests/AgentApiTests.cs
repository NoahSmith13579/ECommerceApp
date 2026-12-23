using System.Net;
using System.Net.Http.Json;
using System.Text.Json;
using Microsoft.EntityFrameworkCore;
using Microsoft.AspNetCore.Hosting;
using Microsoft.Extensions.DependencyInjection;
using ShoppingApp.Data.Worlds;
using ShoppingApp.Models;

namespace ShoppingApp.Tests;

/// <summary>
/// End-to-end checks of the agent API (/api/agent/*): the tools' responses, the error contract,
/// idempotency keys, the token handshake and the eval reset endpoint.
/// Cross-user rules are in <see cref="AuthorizationTests"/>.
/// </summary>
public class AgentApiTests : IClassFixture<ShoppingAppFactory>
{
    private readonly ShoppingAppFactory _factory;

    public AgentApiTests(ShoppingAppFactory factory)
    {
        _factory = factory;
    }

    private static async Task<JsonElement> JsonAsync(HttpResponseMessage response) =>
        await response.Content.ReadFromJsonAsync<JsonElement>();

    private static Task<HttpResponseMessage> PostAsync(HttpClient client, string url, object? body, string? idempotencyKey = null)
    {
        var request = new HttpRequestMessage(HttpMethod.Post, url) { Content = JsonContent.Create(body) };
        if (idempotencyKey != null)
        {
            request.Headers.Add("Idempotency-Key", idempotencyKey);
        }
        return client.SendAsync(request);
    }

    private static async Task AssertErrorAsync(HttpResponseMessage response, HttpStatusCode status, string error)
    {
        Assert.Equal(status, response.StatusCode);
        var body = await JsonAsync(response);
        Assert.Equal(error, body.GetProperty("error").GetString());
        Assert.False(string.IsNullOrEmpty(body.GetProperty("message").GetString()));
    }

    [Fact]
    public async Task Lists_the_users_orders_newest_first()
    {
        var (_, userId, orders) = await _factory.CreateDemoUserAsync();
        var client = _factory.CreateAgentClient(userId);

        var body = await JsonAsync(await client.GetAsync("/api/agent/orders?pageSize=50"));

        Assert.Equal(orders.Count, body.GetProperty("totalCount").GetInt32());
        var list = body.GetProperty("orders").EnumerateArray().ToList();
        Assert.Equal(orders.Values.Order(), list.Select(o => o.GetProperty("id").GetInt32()).Order());
        var placed = list.Select(o => o.GetProperty("placedAt").GetDateTime()).ToList();
        Assert.Equal(placed.OrderByDescending(d => d), placed);
    }

    [Fact]
    public async Task Order_details_include_tracking_flags_and_enum_names()
    {
        var (_, userId, orders) = await _factory.CreateDemoUserAsync();
        var client = _factory.CreateAgentClient(userId);

        var delayed = await JsonAsync(await client.GetAsync($"/api/agent/orders/{orders[DemoCustomerHistory.DelayedParcel]}"));
        var processing = await JsonAsync(await client.GetAsync($"/api/agent/orders/{orders[DemoCustomerHistory.Processing]}"));
        var refunded = await JsonAsync(await client.GetAsync($"/api/agent/orders/{orders[DemoCustomerHistory.ReturnedAndRefunded]}"));

        Assert.Equal("Shipped", delayed.GetProperty("status").GetString());
        var parcel = delayed.GetProperty("shipments").EnumerateArray().Single();
        Assert.True(parcel.GetProperty("canReportLost").GetBoolean());
        Assert.Equal("Delayed", parcel.GetProperty("events").EnumerateArray().Last().GetProperty("status").GetString());
        Assert.False(delayed.GetProperty("canCancel").GetBoolean());

        Assert.True(processing.GetProperty("canCancel").GetBoolean());

        var refund = refunded.GetProperty("refunds").EnumerateArray().Single();
        Assert.Equal(16.49m, refund.GetProperty("amount").GetDecimal());
        Assert.Equal(refunded.GetProperty("returns")[0].GetProperty("id").GetInt32(), refund.GetProperty("returnId").GetInt32());
        Assert.Equal(refunded.GetProperty("total").GetDecimal() - 16.49m, refunded.GetProperty("refundable").GetDecimal());
    }

    [Fact]
    public async Task Missing_order_is_404_with_error_code()
    {
        var (_, userId, _) = await _factory.CreateDemoUserAsync();
        var client = _factory.CreateAgentClient(userId);

        await AssertErrorAsync(await client.GetAsync("/api/agent/orders/999999"), HttpStatusCode.NotFound, "OrderNotFound");
        await AssertErrorAsync(await client.GetAsync("/api/agent/orders/999999/return-eligibility"), HttpStatusCode.NotFound, "OrderNotFound");
    }

    [Fact]
    public async Task Return_eligibility_explains_each_line()
    {
        var (_, userId, orders) = await _factory.CreateDemoUserAsync();
        var client = _factory.CreateAgentClient(userId);

        var finalSale = await JsonAsync(await client.GetAsync($"/api/agent/orders/{orders[DemoCustomerHistory.FinalSale]}/return-eligibility"));
        var expired = await JsonAsync(await client.GetAsync($"/api/agent/orders/{orders[DemoCustomerHistory.OutsideReturnWindow]}/return-eligibility"));

        Assert.All(finalSale.GetProperty("lines").EnumerateArray(), l => Assert.Equal("FinalSale", l.GetProperty("status").GetString()));
        Assert.All(expired.GetProperty("lines").EnumerateArray(), l => Assert.Equal("WindowExpired", l.GetProperty("status").GetString()));
        Assert.Equal(30, expired.GetProperty("returnWindowDays").GetInt32());
    }

    [Fact]
    public async Task Cancel_refunds_in_full_records_the_agent_and_is_idempotent()
    {
        var (_, userId, orders) = await _factory.CreateDemoUserAsync();
        var client = _factory.CreateAgentClient(userId);
        var orderId = orders[DemoCustomerHistory.Processing];

        var first = await PostAsync(client, $"/api/agent/orders/{orderId}/cancel", new { note = "Customer changed their mind" });
        var second = await PostAsync(client, $"/api/agent/orders/{orderId}/cancel", null);

        Assert.Equal(HttpStatusCode.OK, first.StatusCode);
        var firstBody = await JsonAsync(first);
        Assert.Equal("Cancelled", firstBody.GetProperty("status").GetString());
        Assert.False(firstBody.GetProperty("alreadyCancelled").GetBoolean());
        Assert.Equal("Issued", firstBody.GetProperty("refund").GetProperty("status").GetString());
        Assert.Equal("Agent", firstBody.GetProperty("refund").GetProperty("source").GetString());

        Assert.Equal(HttpStatusCode.OK, second.StatusCode);
        var secondBody = await JsonAsync(second);
        Assert.True(secondBody.GetProperty("alreadyCancelled").GetBoolean());
        Assert.Equal(firstBody.GetProperty("refund").GetProperty("id").GetInt32(), secondBody.GetProperty("refund").GetProperty("id").GetInt32());

        var refunds = await _factory.WithDbAsync(c => c.Refunds.CountAsync(r => r.OrderId == orderId));
        Assert.Equal(1, refunds);
    }

    [Fact]
    public async Task Cancelling_a_shipped_order_is_refused_with_422()
    {
        var (_, userId, orders) = await _factory.CreateDemoUserAsync();
        var client = _factory.CreateAgentClient(userId);

        var response = await PostAsync(client, $"/api/agent/orders/{orders[DemoCustomerHistory.InTransit]}/cancel", null);

        await AssertErrorAsync(response, HttpStatusCode.UnprocessableEntity, "NotCancellable");
    }

    [Fact]
    public async Task Creating_actions_require_an_idempotency_key()
    {
        var (_, userId, orders) = await _factory.CreateDemoUserAsync();
        var client = _factory.CreateAgentClient(userId);
        var orderId = orders[DemoCustomerHistory.RecentDelivered];

        await AssertErrorAsync(await PostAsync(client, $"/api/agent/orders/{orderId}/refunds", new { amount = 1m, reason = "x" }),
            HttpStatusCode.BadRequest, "IdempotencyKeyRequired");
        await AssertErrorAsync(await PostAsync(client, "/api/agent/tickets", new { subject = "s", description = "d" }),
            HttpStatusCode.BadRequest, "IdempotencyKeyRequired");
        await AssertErrorAsync(await PostAsync(client, "/api/agent/tickets", new { subject = "s", description = "d" }, new string('k', 65)),
            HttpStatusCode.BadRequest, "IdempotencyKeyTooLong");
    }

    [Fact]
    public async Task Return_replays_with_the_same_key_and_rejects_a_reused_key()
    {
        var (_, userId, orders) = await _factory.CreateDemoUserAsync();
        var client = _factory.CreateAgentClient(userId);
        var orderId = orders[DemoCustomerHistory.RecentDelivered];
        var eligibility = await JsonAsync(await client.GetAsync($"/api/agent/orders/{orderId}/return-eligibility"));
        var shirt = eligibility.GetProperty("lines").EnumerateArray().First(l => l.GetProperty("productName").GetString() == "T-Shirt");
        var shirtId = shirt.GetProperty("orderItemId").GetInt32();
        var request = new { items = new[] { new { orderItemId = shirtId, quantity = 1 } }, reason = "NoLongerNeeded", comment = "Too small" };

        var first = await PostAsync(client, $"/api/agent/orders/{orderId}/returns", request, "return-1");
        var replay = await PostAsync(client, $"/api/agent/orders/{orderId}/returns", request, "return-1");
        var reused = await PostAsync(client, $"/api/agent/orders/{orderId}/returns", request with { comment = "Other" }, "return-1");

        Assert.Equal(HttpStatusCode.Created, first.StatusCode);
        Assert.Equal(HttpStatusCode.OK, replay.StatusCode);
        var firstReturn = (await JsonAsync(first)).GetProperty("return");
        var replayBody = await JsonAsync(replay);
        Assert.True(replayBody.GetProperty("replayed").GetBoolean());
        Assert.Equal(firstReturn.GetProperty("id").GetInt32(), replayBody.GetProperty("return").GetProperty("id").GetInt32());
        Assert.Equal("Approved", firstReturn.GetProperty("status").GetString());
        Assert.Equal("Agent", firstReturn.GetProperty("source").GetString());
        await AssertErrorAsync(reused, HttpStatusCode.Conflict, "IdempotencyKeyReused");

        var returns = await _factory.WithDbAsync(c => c.ReturnRequests.CountAsync(r => r.OrderId == orderId));
        Assert.Equal(1, returns);
    }

    [Fact]
    public async Task Ineligible_return_is_422_with_eligibility_details()
    {
        var (_, userId, orders) = await _factory.CreateDemoUserAsync();
        var client = _factory.CreateAgentClient(userId);
        var orderId = orders[DemoCustomerHistory.FinalSale];
        var detail = await JsonAsync(await client.GetAsync($"/api/agent/orders/{orderId}"));
        var itemId = detail.GetProperty("items")[0].GetProperty("orderItemId").GetInt32();

        var response = await PostAsync(client, $"/api/agent/orders/{orderId}/returns",
            new { items = new[] { new { orderItemId = itemId, quantity = 1 } }, reason = "NoLongerNeeded" }, "final-sale-1");

        Assert.Equal(HttpStatusCode.UnprocessableEntity, response.StatusCode);
        var body = await JsonAsync(response);
        Assert.Equal("NotEligible", body.GetProperty("error").GetString());
        Assert.Equal("FinalSale", body.GetProperty("details").GetProperty("lines")[0].GetProperty("status").GetString());
    }

    [Fact]
    public async Task Refund_follows_the_money_rules()
    {
        var (_, userId, orders) = await _factory.CreateDemoUserAsync();
        var client = _factory.CreateAgentClient(userId);
        var orderId = orders[DemoCustomerHistory.RecentDelivered];
        var total = (await JsonAsync(await client.GetAsync($"/api/agent/orders/{orderId}"))).GetProperty("total").GetDecimal();

        var tooMuch = await PostAsync(client, $"/api/agent/orders/{orderId}/refunds", new { amount = total + 1, reason = "Goodwill" }, "r-1");
        var small = await PostAsync(client, $"/api/agent/orders/{orderId}/refunds", new { amount = 5m, reason = "Late delivery" }, "r-2");
        var badAmount = await PostAsync(client, $"/api/agent/orders/{orderId}/refunds", new { amount = 1.234m, reason = "x" }, "r-3");

        Assert.Equal(HttpStatusCode.UnprocessableEntity, tooMuch.StatusCode);
        var tooMuchBody = await JsonAsync(tooMuch);
        Assert.Equal("ExceedsRefundable", tooMuchBody.GetProperty("error").GetString());
        Assert.Equal(total, tooMuchBody.GetProperty("details").GetProperty("refundable").GetDecimal());

        Assert.Equal(HttpStatusCode.Created, small.StatusCode);
        var refund = (await JsonAsync(small)).GetProperty("refund");
        Assert.Equal("Issued", refund.GetProperty("status").GetString());
        Assert.Equal("Agent", refund.GetProperty("source").GetString());

        await AssertErrorAsync(badAmount, HttpStatusCode.UnprocessableEntity, "InvalidAmount");
    }

    [Fact]
    public async Task Malformed_request_is_400_in_the_same_error_shape()
    {
        var (_, userId, orders) = await _factory.CreateDemoUserAsync();
        var client = _factory.CreateAgentClient(userId);

        var response = await PostAsync(client, $"/api/agent/orders/{orders[DemoCustomerHistory.RecentDelivered]}/returns",
            new { items = new[] { new { orderItemId = 1, quantity = 1 } }, reason = "BecauseISaidSo" }, "bad-1");

        await AssertErrorAsync(response, HttpStatusCode.BadRequest, "InvalidRequest");
    }

    [Fact]
    public async Task Agent_can_open_and_list_tickets()
    {
        var (_, userId, orders) = await _factory.CreateDemoUserAsync();
        var client = _factory.CreateAgentClient(userId);
        var orderId = orders[DemoCustomerHistory.DelayedParcel];

        var created = await PostAsync(client, "/api/agent/tickets",
            new { subject = "Camera lost in transit", description = "Customer reports the parcel as lost.", orderId, priority = "High" }, "t-1");
        var tickets = await JsonAsync(await client.GetAsync("/api/agent/tickets"));

        Assert.Equal(HttpStatusCode.Created, created.StatusCode);
        var ticket = (await JsonAsync(created)).GetProperty("ticket");
        Assert.Equal("Agent", ticket.GetProperty("source").GetString());
        Assert.Equal("High", ticket.GetProperty("priority").GetString());
        Assert.Contains(tickets.EnumerateArray(), t => t.GetProperty("id").GetInt32() == ticket.GetProperty("id").GetInt32());
    }

    [Fact]
    public async Task Policies_are_listed_and_readable()
    {
        var (_, userId, _) = await _factory.CreateDemoUserAsync();
        var client = _factory.CreateAgentClient(userId);

        var list = await JsonAsync(await client.GetAsync("/api/agent/policies"));
        var returns = await JsonAsync(await client.GetAsync("/api/agent/policies/returns"));

        Assert.Contains(list.EnumerateArray(), p => p.GetProperty("slug").GetString() == "refunds");
        Assert.Contains("30 days", returns.GetProperty("markdown").GetString());
        await AssertErrorAsync(await client.GetAsync("/api/agent/policies/nope"), HttpStatusCode.NotFound, "PolicyNotFound");
    }

    [Fact]
    public async Task Signed_in_user_gets_a_working_token_through_the_handshake()
    {
        var (name, _, orders) = await _factory.CreateDemoUserAsync();
        var browser = _factory.CreateClientFor(name);
        var antiforgery = await ShoppingAppFactory.GetAntiforgeryTokenAsync(browser, "/Support/Create");

        var request = new HttpRequestMessage(HttpMethod.Post, "/api/agent/token");
        request.Headers.Add("RequestVerificationToken", antiforgery);
        var response = await browser.SendAsync(request);

        Assert.Equal(HttpStatusCode.OK, response.StatusCode);
        var body = await JsonAsync(response);
        Assert.True(body.GetProperty("expiresAt").GetDateTime() > DateTime.UtcNow);
        var agent = _factory.CreateAgentClientWithToken(body.GetProperty("token").GetString()!);
        var order = await agent.GetAsync($"/api/agent/orders/{orders[DemoCustomerHistory.Processing]}");
        Assert.Equal(HttpStatusCode.OK, order.StatusCode);
    }

    [Fact]
    public async Task Eval_reset_is_not_available_unless_enabled()
    {
        var response = await _factory.CreateClientFor(null).PostAsync("/api/eval/reset", null);

        Assert.Equal(HttpStatusCode.NotFound, response.StatusCode);
    }
}

public class EvalApiTests : IClassFixture<EvalEnabledAppFactory>
{
    private readonly EvalEnabledAppFactory _factory;

    public EvalApiTests(EvalEnabledAppFactory factory)
    {
        _factory = factory;
    }

    [Fact]
    public async Task Reset_requires_the_eval_key()
    {
        var client = _factory.CreateClientFor(null);
        client.DefaultRequestHeaders.Add("X-Eval-Key", "wrong");

        var response = await client.PostAsync("/api/eval/reset", null);

        Assert.Equal(HttpStatusCode.Unauthorized, response.StatusCode);
    }

    [Fact]
    public async Task Reset_creates_an_isolated_seeded_customer_with_a_token()
    {
        var client = _factory.CreateClientFor(null);
        client.DefaultRequestHeaders.Add("X-Eval-Key", EvalEnabledAppFactory.EvalKey);

        var first = await (await client.PostAsync("/api/eval/reset", null)).Content.ReadFromJsonAsync<JsonElement>();
        var second = await (await client.PostAsync("/api/eval/reset", null)).Content.ReadFromJsonAsync<JsonElement>();

        Assert.NotEqual(first.GetProperty("userId").GetString(), second.GetProperty("userId").GetString());
        var orders = first.GetProperty("orders");
        Assert.Equal(9, orders.EnumerateObject().Count());

        var agent = _factory.CreateAgentClientWithToken(first.GetProperty("token").GetString()!);
        var processing = orders.GetProperty(DemoCustomerHistory.Processing).GetInt32();
        var detail = await agent.GetFromJsonAsync<JsonElement>($"/api/agent/orders/{processing}");
        Assert.Equal("Processing", detail.GetProperty("status").GetString());

        var isGuest = await _factory.WithDbAsync(c => c.Users.Where(u => u.Id == first.GetProperty("userId").GetString())
            .Select(u => u.IsGuest).SingleAsync());
        Assert.True(isGuest);
    }
}

public class FixedWorldTests
{
    private static HttpClient EvalClient(ShoppingAppFactory factory)
    {
        var client = factory.CreateClientFor(null);
        client.DefaultRequestHeaders.Add("X-Eval-Key", EvalEnabledAppFactory.EvalKey);
        return client;
    }

    /// <summary>Everything the agent can read about a freshly reset customer, and a cancellation, as raw JSON.</summary>
    private static async Task<List<string>> PlayAsync(ShoppingAppFactory factory)
    {
        var response = await EvalClient(factory).PostAsync("/api/eval/reset?wipe=true", null);
        response.EnsureSuccessStatusCode();
        var world = await response.Content.ReadFromJsonAsync<JsonElement>();
        var orders = world.GetProperty("orders");
        var agent = factory.CreateAgentClientWithToken(world.GetProperty("token").GetString()!);

        var seen = new List<string> { world.GetProperty("userId").GetString()!, orders.GetRawText() };
        foreach (var order in orders.EnumerateObject())
        {
            seen.Add(await agent.GetStringAsync($"/api/agent/orders/{order.Value.GetInt32()}"));
        }
        seen.Add(await agent.GetStringAsync("/api/agent/orders"));
        seen.Add(await agent.GetStringAsync("/api/agent/tickets"));
        var cancelled = await agent.PostAsJsonAsync(
            $"/api/agent/orders/{orders.GetProperty(DemoCustomerHistory.Processing).GetInt32()}/cancel", new { note = "x" });
        cancelled.EnsureSuccessStatusCode();
        seen.Add(await cancelled.Content.ReadAsStringAsync());
        return seen;
    }

    [Fact]
    public async Task A_wiped_fixed_world_is_byte_identical_every_time_and_in_every_process()
    {
        using var factory = new FixedWorldAppFactory();
        using var restarted = new FixedWorldAppFactory();

        var first = await PlayAsync(factory);

        Assert.Equal(first, await PlayAsync(factory));
        Assert.Equal(first, await PlayAsync(restarted));
    }

    [Fact]
    public async Task A_second_customer_joins_the_first_when_not_wiping()
    {
        using var factory = new FixedWorldAppFactory();
        var client = EvalClient(factory);

        await client.PostAsync("/api/eval/reset?wipe=true", null);
        var second = await (await client.PostAsync("/api/eval/reset", null)).Content.ReadFromJsonAsync<JsonElement>();

        Assert.Equal("fixed-2", second.GetProperty("userId").GetString());
        Assert.Equal(2, await factory.WithDbAsync(c => c.Users.CountAsync()));
    }

    [Fact]
    public async Task Wiping_is_refused_with_a_running_clock_or_registered_users()
    {
        using var live = new EvalEnabledAppFactory();
        using var used = new FixedWorldAppFactory();
        await used.CreateDemoUserAsync(); // not a guest

        foreach (var factory in new ShoppingAppFactory[] { live, used })
        {
            var response = await EvalClient(factory).PostAsync("/api/eval/reset?wipe=true", null);
            Assert.Equal(HttpStatusCode.Conflict, response.StatusCode);
        }
        Assert.Equal(1, await used.WithDbAsync(c => c.Users.CountAsync()));
    }

    [Fact]
    public void The_clock_is_never_fixed_unless_evals_are_enabled()
    {
        using var factory = new ShoppingAppFactory();
        using var configured = factory.WithWebHostBuilder(b => b.UseSetting("Eval:FixedNow", "2026-06-15T12:00:00Z"));

        Assert.Same(TimeProvider.System, configured.Services.GetRequiredService<TimeProvider>());
    }
}
