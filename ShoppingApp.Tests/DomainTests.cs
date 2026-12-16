using Microsoft.EntityFrameworkCore;
using ShoppingApp.Data;
using ShoppingApp.Data.Worlds;
using ShoppingApp.Models;
using ShoppingApp.Services;

namespace ShoppingApp.Tests;

/// <summary>
/// Rules for returns, refunds, cancellation and tickets, checked against the demo customer's
/// scripted history at a fixed clock.
/// </summary>
public class DomainTests : IDisposable
{
    private readonly TestDatabase _db = new();
    private readonly TestServices _services = new();
    private readonly string _userId;
    private readonly IReadOnlyDictionary<string, int> _orderIds;

    public DomainTests()
    {
        using var context = _db.CreateContext();
        _userId = TestDatabase.AddUser(context, "demo").Id;
        var orders = DemoCustomerHistory.SeedAsync(context, _userId, _services.Now).GetAwaiter().GetResult();
        context.SaveChanges();
        _orderIds = orders.ToDictionary(kv => kv.Key, kv => kv.Value.Id);
    }

    public void Dispose() => _db.Dispose();

    private int Order(string key) => _orderIds[key];

    // ---------- Demo world ----------

    [Fact]
    public async Task Demo_history_has_one_order_per_situation_in_the_expected_state()
    {
        using var context = _db.CreateContext();
        var statuses = await context.Orders.Where(o => o.UserId == _userId).ToDictionaryAsync(o => o.Id, o => o.Status);

        Assert.Equal(9, statuses.Count);
        Assert.Equal(OrderStatus.Delivered, statuses[Order(DemoCustomerHistory.RecentDelivered)]);
        Assert.Equal(OrderStatus.Delivered, statuses[Order(DemoCustomerHistory.OutsideReturnWindow)]);
        Assert.Equal(OrderStatus.Shipped, statuses[Order(DemoCustomerHistory.InTransit)]);
        Assert.Equal(OrderStatus.PartiallyShipped, statuses[Order(DemoCustomerHistory.PartiallyShipped)]);
        Assert.Equal(OrderStatus.Processing, statuses[Order(DemoCustomerHistory.Processing)]);
        Assert.Equal(OrderStatus.Shipped, statuses[Order(DemoCustomerHistory.DelayedParcel)]);
        Assert.Equal(OrderStatus.Delivered, statuses[Order(DemoCustomerHistory.FinalSale)]);
        Assert.Equal(OrderStatus.Delivered, statuses[Order(DemoCustomerHistory.ReturnedAndRefunded)]);
        Assert.Equal(OrderStatus.Cancelled, statuses[Order(DemoCustomerHistory.Cancelled)]);
        Assert.Equal(1, await context.SupportTickets.CountAsync(t => t.UserId == _userId));
    }

    [Fact]
    public async Task Demo_history_is_deterministic()
    {
        string Snapshot(ApplicationDbContext c, string userId) => string.Join("\n", c.Orders
            .Where(o => o.UserId == userId).Include(o => o.Shipments).ThenInclude(s => s.Events).AsSplitQuery()
            .AsEnumerable().OrderBy(o => o.OrderDate)
            .Select(o => $"{o.OrderDate:O}|{o.Status}|{o.TotalPrice}|" + string.Join(",", o.Shipments.Select(s =>
                $"{s.TrackingNumber.Length}:{s.Status}:{s.EstimatedDelivery:O}:{s.Events.Count}"))));

        using var context = _db.CreateContext();
        var other = TestDatabase.AddUser(context, "demo2").Id;
        await DemoCustomerHistory.SeedAsync(context, other, _services.Now);
        await context.SaveChangesAsync();

        Assert.Equal(Snapshot(context, _userId), Snapshot(context, other));
    }

    [Fact]
    public async Task Delayed_parcel_can_be_reported_lost_but_in_transit_parcel_cannot()
    {
        using var context = _db.CreateContext();
        var shipments = await context.Shipments.Include(s => s.Order).Where(s => s.Order!.UserId == _userId).ToListAsync();

        var delayed = shipments.Single(s => s.OrderId == Order(DemoCustomerHistory.DelayedParcel));
        var moving = shipments.Single(s => s.OrderId == Order(DemoCustomerHistory.InTransit));

        Assert.True(_services.Policy.CanReportLost(delayed, _services.Now));
        Assert.False(_services.Policy.CanReportLost(moving, _services.Now));
    }

    // ---------- Return eligibility ----------

    [Fact]
    public async Task Recently_delivered_items_are_returnable_for_30_days_from_delivery()
    {
        using var context = _db.CreateContext();
        var eligibility = (await _services.Returns(context).GetEligibilityAsync(_userId, Order(DemoCustomerHistory.RecentDelivered)))!;

        Assert.All(eligibility.Lines, l => Assert.Equal(ReturnLineStatus.Eligible, l.Status));
        var shirts = eligibility.Lines.Single(l => l.ProductName == "T-Shirt");
        Assert.Equal(2, shirts.ReturnableQuantity);
        Assert.Equal(_services.Now.AddDays(-5).AddDays(30), shirts.ReturnBy);
    }

    [Fact]
    public async Task Items_delivered_more_than_30_days_ago_are_not_returnable()
    {
        using var context = _db.CreateContext();
        var line = (await _services.Returns(context).GetEligibilityAsync(_userId, Order(DemoCustomerHistory.OutsideReturnWindow)))!.Lines.Single();

        Assert.Equal(ReturnLineStatus.WindowExpired, line.Status);
        Assert.Equal(0, line.ReturnableQuantity);
    }

    [Fact]
    public async Task Return_window_closes_exactly_30_days_after_delivery()
    {
        using var context = _db.CreateContext();
        var returns = _services.Returns(context);
        var orderId = Order(DemoCustomerHistory.RecentDelivered);

        _services.Clock.Advance(TimeSpan.FromDays(25)); // delivered 5 days before start: now exactly day 30
        Assert.Equal(ReturnLineStatus.Eligible, (await returns.GetEligibilityAsync(_userId, orderId))!.Lines[0].Status);

        _services.Clock.Advance(TimeSpan.FromSeconds(1));
        Assert.Equal(ReturnLineStatus.WindowExpired, (await returns.GetEligibilityAsync(_userId, orderId))!.Lines[0].Status);
    }

    [Fact]
    public async Task Undelivered_items_are_not_returnable_and_partial_shipments_count_per_item()
    {
        using var context = _db.CreateContext();
        var returns = _services.Returns(context);

        var inTransit = (await returns.GetEligibilityAsync(_userId, Order(DemoCustomerHistory.InTransit)))!;
        Assert.Equal(ReturnLineStatus.NotDelivered, inTransit.Lines.Single().Status);
        Assert.False(inTransit.AnyReturnable);

        var partial = (await returns.GetEligibilityAsync(_userId, Order(DemoCustomerHistory.PartiallyShipped)))!;
        Assert.Equal(ReturnLineStatus.Eligible, partial.Lines.Single(l => l.ProductName == "Coffee Maker").Status);
        Assert.Equal(ReturnLineStatus.NotDelivered, partial.Lines.Single(l => l.ProductName == "Potting Soil").Status);
    }

    [Fact]
    public async Task Final_sale_items_can_only_be_returned_when_damaged_or_wrong()
    {
        using var context = _db.CreateContext();
        var returns = _services.Returns(context);
        var orderId = Order(DemoCustomerHistory.FinalSale);
        var shampoo = (await returns.GetEligibilityAsync(_userId, orderId))!.Lines.Single(l => l.ProductName == "Shampoo");
        Assert.Equal(ReturnLineStatus.FinalSale, shampoo.Status);

        var changedMind = await returns.CreateReturnAsync(_userId, orderId, new[] { new ReturnLineRequest(shampoo.OrderItemId, 1) },
            ReturnReason.NoLongerNeeded, null, ActionSource.Customer);
        var damaged = await returns.CreateReturnAsync(_userId, orderId, new[] { new ReturnLineRequest(shampoo.OrderItemId, 1) },
            ReturnReason.Damaged, "Bottle leaked", ActionSource.Customer);

        Assert.Equal(CreateReturnError.NotEligible, changedMind.Error);
        Assert.True(damaged.Succeeded);
        Assert.Equal(ReturnStatus.Approved, damaged.Return!.Status);
    }

    [Fact]
    public async Task Already_returned_units_are_subtracted_and_cannot_be_returned_twice()
    {
        using var context = _db.CreateContext();
        var returns = _services.Returns(context);
        var orderId = Order(DemoCustomerHistory.ReturnedAndRefunded);
        var oil = (await returns.GetEligibilityAsync(_userId, orderId))!.Lines.Single();
        Assert.Equal(1, oil.AlreadyReturnedQuantity);
        Assert.Equal(1, oil.ReturnableQuantity);

        var tooMany = await returns.CreateReturnAsync(_userId, orderId, new[] { new ReturnLineRequest(oil.OrderItemId, 2) },
            ReturnReason.NoLongerNeeded, null, ActionSource.Customer);
        var rest = await returns.CreateReturnAsync(_userId, orderId, new[] { new ReturnLineRequest(oil.OrderItemId, 1) },
            ReturnReason.NoLongerNeeded, null, ActionSource.Customer);
        var after = (await returns.GetEligibilityAsync(_userId, orderId))!.Lines.Single();

        Assert.Equal(CreateReturnError.InvalidQuantity, tooMany.Error);
        Assert.True(rest.Succeeded);
        Assert.Equal(ReturnLineStatus.FullyReturned, after.Status);
    }

    [Fact]
    public async Task Return_with_same_idempotency_key_is_created_once()
    {
        using var context = _db.CreateContext();
        var returns = _services.Returns(context);
        var orderId = Order(DemoCustomerHistory.RecentDelivered);
        var shirt = (await returns.GetEligibilityAsync(_userId, orderId))!.Lines.Single(l => l.ProductName == "T-Shirt");
        var lines = new[] { new ReturnLineRequest(shirt.OrderItemId, 1) };

        var first = await returns.CreateReturnAsync(_userId, orderId, lines, ReturnReason.NoLongerNeeded, null, ActionSource.Agent, "key-1");
        var retry = await returns.CreateReturnAsync(_userId, orderId, lines, ReturnReason.NoLongerNeeded, null, ActionSource.Agent, "key-1");
        var reused = await returns.CreateReturnAsync(_userId, orderId, new[] { new ReturnLineRequest(shirt.OrderItemId, 2) },
            ReturnReason.NoLongerNeeded, null, ActionSource.Agent, "key-1");

        Assert.True(first.Succeeded);
        Assert.False(first.Replayed);
        Assert.True(retry.Succeeded);
        Assert.True(retry.Replayed);
        Assert.Equal(first.Return!.Id, retry.Return!.Id);
        Assert.Equal(CreateReturnError.IdempotencyKeyReused, reused.Error);
        Assert.Equal(1, await context.ReturnRequests.CountAsync(r => r.IdempotencyKey == "key-1"));
    }

    [Fact]
    public async Task Returns_on_another_users_order_behave_as_not_found()
    {
        using var context = _db.CreateContext();
        var mallory = TestDatabase.AddUser(context, "mallory").Id;
        var returns = _services.Returns(context);
        var orderId = Order(DemoCustomerHistory.RecentDelivered);

        Assert.Null(await returns.GetEligibilityAsync(mallory, orderId));
        var result = await returns.CreateReturnAsync(mallory, orderId, new[] { new ReturnLineRequest(1, 1) },
            ReturnReason.Damaged, null, ActionSource.Customer);
        Assert.Equal(CreateReturnError.OrderNotFound, result.Error);
    }

    // ---------- Refunds ----------

    [Fact]
    public async Task Refunds_up_to_the_limit_are_issued_and_larger_ones_wait_for_approval()
    {
        using var context = _db.CreateContext();
        var refunds = _services.Refunds(context);

        var small = await refunds.RequestRefundAsync(_userId, Order(DemoCustomerHistory.RecentDelivered), 7.00m, "Shirt arrived torn", ActionSource.Agent);
        var large = await refunds.RequestRefundAsync(_userId, Order(DemoCustomerHistory.DelayedParcel), 70.00m, "Parcel lost", ActionSource.Agent);
        var limit = await refunds.RequestRefundAsync(_userId, Order(DemoCustomerHistory.OutsideReturnWindow), 50.00m, "Goodwill", ActionSource.Staff);

        Assert.Equal(RefundStatus.Issued, small.Refund!.Status);
        Assert.Equal(RefundStatus.PendingApproval, large.Refund!.Status);
        Assert.Equal(RefundStatus.Issued, limit.Refund!.Status);
    }

    [Fact]
    public async Task Refunds_cannot_exceed_what_is_left_on_the_order()
    {
        using var context = _db.CreateContext();
        var refunds = _services.Refunds(context);
        var orderId = Order(DemoCustomerHistory.ReturnedAndRefunded); // 2 × 16.49, 16.49 already refunded

        Assert.Equal(16.49m, await refunds.GetRefundableAmountAsync(_userId, orderId));
        var tooMuch = await refunds.RequestRefundAsync(_userId, orderId, 16.50m, "Second bottle", ActionSource.Agent);
        var exact = await refunds.RequestRefundAsync(_userId, orderId, 16.49m, "Second bottle", ActionSource.Agent);

        Assert.Equal(RefundError.ExceedsRefundable, tooMuch.Error);
        Assert.True(exact.Succeeded);
        Assert.Equal(0m, await refunds.GetRefundableAmountAsync(_userId, orderId));
        Assert.Equal(0m, await refunds.GetRefundableAmountAsync(_userId, Order(DemoCustomerHistory.Cancelled)));
    }

    [Theory]
    [InlineData(0)]
    [InlineData(-5)]
    [InlineData(1.001)]
    public async Task Refund_amount_must_be_positive_whole_cents(decimal amount)
    {
        using var context = _db.CreateContext();
        var result = await _services.Refunds(context).RequestRefundAsync(_userId, Order(DemoCustomerHistory.RecentDelivered), amount, "x", ActionSource.Agent);
        Assert.Equal(RefundError.InvalidAmount, result.Error);
    }

    [Fact]
    public async Task Refund_with_same_idempotency_key_is_issued_once()
    {
        using var context = _db.CreateContext();
        var refunds = _services.Refunds(context);
        var orderId = Order(DemoCustomerHistory.RecentDelivered);

        var first = await refunds.RequestRefundAsync(_userId, orderId, 5.00m, "Late delivery", ActionSource.Agent, idempotencyKey: "r-1");
        var retry = await refunds.RequestRefundAsync(_userId, orderId, 5.00m, "Late delivery", ActionSource.Agent, idempotencyKey: "r-1");
        var reused = await refunds.RequestRefundAsync(_userId, orderId, 6.00m, "Late delivery", ActionSource.Agent, idempotencyKey: "r-1");

        Assert.True(retry.Replayed);
        Assert.Equal(first.Refund!.Id, retry.Refund!.Id);
        Assert.Equal(RefundError.IdempotencyKeyReused, reused.Error);
        Assert.Equal(1, await context.Refunds.CountAsync(r => r.OrderId == orderId));
    }

    [Fact]
    public async Task Issued_refund_for_a_return_marks_the_return_refunded()
    {
        using var context = _db.CreateContext();
        var orderId = Order(DemoCustomerHistory.RecentDelivered);
        var returns = _services.Returns(context);
        var beanie = (await returns.GetEligibilityAsync(_userId, orderId))!.Lines.Single(l => l.ProductName == "Beanie");
        var request = (await returns.CreateReturnAsync(_userId, orderId, new[] { new ReturnLineRequest(beanie.OrderItemId, 1) },
            ReturnReason.NotAsDescribed, null, ActionSource.Customer)).Return!;

        var refund = await _services.Refunds(context).RequestRefundAsync(_userId, orderId, 11.00m, "Returned beanie", ActionSource.Staff, request.Id);

        Assert.True(refund.Succeeded);
        using var verify = _db.CreateContext();
        Assert.Equal(ReturnStatus.Refunded, (await verify.ReturnRequests.SingleAsync(r => r.Id == request.Id)).Status);
    }

    [Fact]
    public async Task A_return_is_refunded_at_most_once_even_with_a_new_idempotency_key()
    {
        using var context = _db.CreateContext();
        var orderId = Order(DemoCustomerHistory.RecentDelivered);
        var returns = _services.Returns(context);
        var beanie = (await returns.GetEligibilityAsync(_userId, orderId))!.Lines.Single(l => l.ProductName == "Beanie");
        var request = (await returns.CreateReturnAsync(_userId, orderId, new[] { new ReturnLineRequest(beanie.OrderItemId, 1) },
            ReturnReason.NotAsDescribed, null, ActionSource.Customer)).Return!;
        var refunds = _services.Refunds(context);

        var tooMuch = await refunds.RequestRefundAsync(_userId, orderId, 11.01m, "Returned beanie", ActionSource.Agent, request.Id, "a");
        var first = await refunds.RequestRefundAsync(_userId, orderId, 11.00m, "Returned beanie", ActionSource.Agent, request.Id, "b");
        var newKey = await refunds.RequestRefundAsync(_userId, orderId, 11.00m, "Returned beanie", ActionSource.Agent, request.Id, "c");
        var noKey = await refunds.RequestRefundAsync(_userId, orderId, 1.00m, "Returned beanie", ActionSource.Agent, request.Id);

        Assert.Equal(RefundError.ExceedsReturnValue, tooMuch.Error);
        Assert.True(first.Succeeded);
        Assert.Equal(RefundError.ReturnAlreadyRefunded, newKey.Error);
        Assert.Equal(RefundError.ReturnAlreadyRefunded, noKey.Error);
        using var verify = _db.CreateContext();
        Assert.Equal(1, await verify.Refunds.CountAsync(r => r.ReturnRequestId == request.Id));
    }

    [Fact]
    public async Task Concurrent_refunds_cannot_together_exceed_the_order_total()
    {
        // Two callers both read 16.49 as refundable, then both try to take it.
        var orderId = Order(DemoCustomerHistory.ReturnedAndRefunded);
        using var a = _db.CreateContext();
        using var b = _db.CreateContext();
        var orderInA = await a.Orders.Include(o => o.Refunds).SingleAsync(o => o.Id == orderId);
        Assert.Equal(16.49m, RefundService.RefundableAmount(orderInA));

        var winner = await _services.Refunds(b).RequestRefundAsync(_userId, orderId, 16.49m, "Second bottle", ActionSource.Agent, idempotencyKey: "x");

        // The stale copy's write is rejected by the version token instead of refunding a second time.
        orderInA.Refunds.Add(new Refund { Amount = 16.49m, Reason = "Second bottle", Status = RefundStatus.Issued, CreatedAt = DateTime.UtcNow });
        orderInA.Touch();
        await Assert.ThrowsAsync<DbUpdateConcurrencyException>(() => a.SaveChangesAsync());

        // What DbRetry does next: drop the stale data and decide again on fresh data.
        a.ChangeTracker.Clear();
        var loser = await _services.Refunds(a).RequestRefundAsync(_userId, orderId, 16.49m, "Second bottle", ActionSource.Agent, idempotencyKey: "y");

        Assert.True(winner.Succeeded);
        Assert.Equal(RefundError.ExceedsRefundable, loser.Error);
        using var verify = _db.CreateContext();
        Assert.Equal(16.49m * 2, await verify.Refunds.Where(r => r.OrderId == orderId && r.Status != RefundStatus.Rejected).SumAsync(r => r.Amount));
    }

    // ---------- Cancellation ----------

    [Fact]
    public async Task Processing_order_cancels_with_full_refund_and_cancelling_again_is_a_no_op()
    {
        using var context = _db.CreateContext();
        var orders = _services.Orders(context);
        var orderId = Order(DemoCustomerHistory.Processing);

        var first = await orders.CancelOrderAsync(_userId, orderId, ActionSource.Agent);
        var again = await orders.CancelOrderAsync(_userId, orderId, ActionSource.Agent);

        Assert.True(first.Succeeded);
        Assert.False(first.AlreadyCancelled);
        Assert.Equal(21.00m, first.Refund!.Amount); // 2 × Frisbee 10.50
        Assert.Equal(RefundStatus.Issued, first.Refund.Status);
        Assert.True(again.Succeeded);
        Assert.True(again.AlreadyCancelled);
        Assert.Equal(first.Refund.Id, again.Refund!.Id);
        using var verify = _db.CreateContext();
        Assert.Equal(1, await verify.Refunds.CountAsync(r => r.OrderId == orderId));
    }

    [Fact]
    public async Task Shipped_orders_cannot_be_cancelled()
    {
        using var context = _db.CreateContext();
        var orders = _services.Orders(context);

        Assert.Equal(CancelOrderError.NotCancellable, (await orders.CancelOrderAsync(_userId, Order(DemoCustomerHistory.InTransit), ActionSource.Customer)).Error);
        Assert.Equal(CancelOrderError.NotCancellable, (await orders.CancelOrderAsync(_userId, Order(DemoCustomerHistory.PartiallyShipped), ActionSource.Customer)).Error);
    }

    [Fact]
    public async Task Cancelling_another_users_order_behaves_as_not_found()
    {
        using var context = _db.CreateContext();
        var mallory = TestDatabase.AddUser(context, "mallory").Id;

        var result = await _services.Orders(context).CancelOrderAsync(mallory, Order(DemoCustomerHistory.Processing), ActionSource.Customer);

        Assert.Equal(CancelOrderError.NotFound, result.Error);
    }

    // ---------- Tickets ----------

    [Fact]
    public async Task Tickets_are_idempotent_and_cannot_reference_other_users_orders()
    {
        using var context = _db.CreateContext();
        var mallory = TestDatabase.AddUser(context, "mallory").Id;
        var tickets = _services.Tickets(context);
        var orderId = Order(DemoCustomerHistory.DelayedParcel);

        var foreign = await tickets.CreateTicketAsync(mallory, "Hi", "Show me this order", orderId, TicketPriority.Normal, ActionSource.Agent);
        var first = await tickets.CreateTicketAsync(_userId, "Lost parcel", "Camera never arrived", orderId, TicketPriority.High, ActionSource.Agent, "t-1");
        var retry = await tickets.CreateTicketAsync(_userId, "Lost parcel", "Camera never arrived", orderId, TicketPriority.High, ActionSource.Agent, "t-1");

        Assert.Equal(CreateTicketError.OrderNotFound, foreign.Error);
        Assert.True(retry.Replayed);
        Assert.Equal(first.Ticket!.Id, retry.Ticket!.Id);
        Assert.Equal(2, (await tickets.GetTicketsAsync(_userId)).Count); // seeded one + this one
    }
}

public class CheckoutAndFulfillmentTests : IDisposable
{
    private readonly TestDatabase _db = new();
    private readonly TestServices _services = new();

    public void Dispose() => _db.Dispose();

    private async Task<(string UserId, int AddressId)> UserWithCartAsync(ApplicationDbContext context)
    {
        var user = TestDatabase.AddUser(context, "shopper");
        var address = TestDatabase.AddAddress(context, user.Id);
        var cart = _services.Cart(context);
        await cart.AddItem(user.Id, (await context.Products.SingleAsync(p => p.Name == "Frisbee")).Id);
        await cart.AddItem(user.Id, (await context.Products.SingleAsync(p => p.Name == "Beanie")).Id);
        return (user.Id, address.Id);
    }

    [Fact]
    public async Task Placing_an_order_twice_with_the_same_key_places_it_once()
    {
        using var context = _db.CreateContext();
        var (userId, addressId) = await UserWithCartAsync(context);
        var orders = _services.Orders(context);

        var first = await orders.PlaceOrderAsync(userId, addressId, "checkout-1");
        var doubleClick = await orders.PlaceOrderAsync(userId, addressId, "checkout-1");

        Assert.True(first.Succeeded);
        Assert.True(doubleClick.Succeeded);
        Assert.True(doubleClick.Replayed);
        Assert.Equal(first.Order!.Id, doubleClick.Order!.Id);
        using var verify = _db.CreateContext();
        Assert.Equal(1, await verify.Orders.CountAsync(o => o.UserId == userId));
    }

    [Fact]
    public async Task Simulated_order_moves_through_fulfillment_as_time_passes()
    {
        _services.Simulation.Enabled = true;
        using var context = _db.CreateContext();
        var (userId, addressId) = await UserWithCartAsync(context);
        var orderId = (await _services.Orders(context).PlaceOrderAsync(userId, addressId)).Order!.Id;

        async Task<Order> ReadAsync()
        {
            using var c = _db.CreateContext();
            return (await _services.Orders(c).GetOrderAsync(userId, orderId))!;
        }

        Assert.Equal(OrderStatus.Placed, (await ReadAsync()).Status);

        _services.Clock.Advance(TimeSpan.FromMinutes(1));
        Assert.Equal(OrderStatus.Processing, (await ReadAsync()).Status);

        _services.Clock.Advance(TimeSpan.FromMinutes(2));
        var shipped = await ReadAsync();
        Assert.Equal(OrderStatus.Shipped, shipped.Status);
        var parcel = Assert.Single(shipped.Shipments);
        Assert.Equal(2, parcel.Items.Sum(i => i.Quantity));

        // Reading late catches up on every missed stage, with the timestamps they should have had.
        _services.Clock.Advance(TimeSpan.FromHours(1));
        var delivered = await ReadAsync();
        Assert.Equal(OrderStatus.Delivered, delivered.Status);
        Assert.Equal(TestServices.Start.UtcDateTime.AddMinutes(10), Assert.Single(delivered.Shipments).DeliveredAt);
        Assert.Equal(new[] { OrderStatus.Placed, OrderStatus.Processing, OrderStatus.Shipped, OrderStatus.Delivered },
            delivered.StatusHistory.OrderBy(e => e.OccurredAt).ThenBy(e => e.Id).Select(e => e.Status));

        // Delivered simulated orders are returnable like any other.
        using var c = _db.CreateContext();
        Assert.True((await _services.Returns(c).GetEligibilityAsync(userId, orderId))!.AnyReturnable);
    }

    [Fact]
    public async Task Orders_placed_with_simulation_off_stay_placed()
    {
        using var context = _db.CreateContext();
        var (userId, addressId) = await UserWithCartAsync(context);
        var orderId = (await _services.Orders(context).PlaceOrderAsync(userId, addressId)).Order!.Id;

        _services.Clock.Advance(TimeSpan.FromDays(3));
        using var c = _db.CreateContext();
        Assert.Equal(OrderStatus.Placed, (await _services.Orders(c).GetOrderAsync(userId, orderId))!.Status);
    }

    [Fact]
    public async Task Conflicting_writes_to_an_order_are_retried_on_fresh_data()
    {
        using var setup = _db.CreateContext();
        var (userId, addressId) = await UserWithCartAsync(setup);
        var orderId = (await _services.Orders(setup).PlaceOrderAsync(userId, addressId)).Order!.Id;

        using var context = _db.CreateContext();
        int attempts = 0;
        var versionSeen = await DbRetry.ExecuteAsync(context, async () =>
        {
            attempts++;
            var order = await context.Orders.SingleAsync(o => o.Id == orderId);
            if (attempts == 1)
            {
                // Another request updates the same order between our read and our write.
                using var other = _db.CreateContext();
                (await other.Orders.SingleAsync(o => o.Id == orderId)).Touch();
                await other.SaveChangesAsync();
            }
            var seen = order.Version;
            order.Touch();
            await context.SaveChangesAsync();
            return seen;
        });

        Assert.Equal(2, attempts);
        Assert.Equal(1, versionSeen); // the retry saw the other request's write
    }
}
