using Microsoft.Extensions.Options;
using Microsoft.Extensions.Time.Testing;
using ShoppingApp.Data;
using ShoppingApp.Services;

namespace ShoppingApp.Tests;

/// <summary>
/// Builds services against a test context with a controllable clock and default policy.
/// The clock starts at a fixed instant so date-based rules are exact.
/// </summary>
public sealed class TestServices
{
    public static readonly DateTimeOffset Start = new(2026, 6, 15, 12, 0, 0, TimeSpan.Zero);

    public FakeTimeProvider Clock { get; } = new(Start);
    public ShopPolicy Policy { get; } = new();
    public FulfillmentSimulationOptions Simulation { get; } = new() { Enabled = false };

    public DateTime Now => Clock.GetUtcNow().UtcDateTime;

    public ShoppingCartService Cart(ApplicationDbContext context) => new(context);

    public FulfillmentSimulator Simulator(ApplicationDbContext context) =>
        new(context, Clock, Options.Create(Simulation));

    public OrderService Orders(ApplicationDbContext context) =>
        new(context, Cart(context), Simulator(context), Clock, Options.Create(Simulation));

    public ReturnService Returns(ApplicationDbContext context) => new(context, Clock, Options.Create(Policy));

    public RefundService Refunds(ApplicationDbContext context) => new(context, Clock, Options.Create(Policy));

    public SupportTicketService Tickets(ApplicationDbContext context) => new(context, Clock);
}
