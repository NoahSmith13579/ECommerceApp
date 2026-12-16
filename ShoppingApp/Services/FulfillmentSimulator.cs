using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Options;
using ShoppingApp.Data;
using ShoppingApp.Models;

namespace ShoppingApp.Services
{
    /// <summary>Bound from the "FulfillmentSimulation" configuration section.</summary>
    public class FulfillmentSimulationOptions
    {
        public const string SectionName = "FulfillmentSimulation";

        /// <summary>When true, orders placed at checkout are marked for simulated fulfillment. Off in tests and evals.</summary>
        public bool Enabled { get; set; }

        // Offsets from the order date. Compressed so a demo visitor sees an order progress within minutes.
        public TimeSpan ProcessingAfter { get; set; } = TimeSpan.FromMinutes(1);
        public TimeSpan ShippedAfter { get; set; } = TimeSpan.FromMinutes(3);
        public TimeSpan OutForDeliveryAfter { get; set; } = TimeSpan.FromMinutes(6);
        public TimeSpan DeliveredAfter { get; set; } = TimeSpan.FromMinutes(10);
    }

    /// <summary>
    /// Stands in for a warehouse: moves simulated orders along their timeline.
    /// It runs lazily when a user's orders are read, not on a timer, so an idle site makes no
    /// database calls and a serverless database can pause.
    /// </summary>
    public interface IFulfillmentSimulator
    {
        Task AdvanceAsync(string userId);
    }

    public class FulfillmentSimulator : IFulfillmentSimulator
    {
        public const string Carrier = "ShipFast";

        private static readonly OrderStatus[] OpenStatuses =
            { OrderStatus.Placed, OrderStatus.Processing, OrderStatus.Shipped };

        private readonly ApplicationDbContext _context;
        private readonly TimeProvider _clock;
        private readonly FulfillmentSimulationOptions _options;

        public FulfillmentSimulator(ApplicationDbContext context, TimeProvider clock, IOptions<FulfillmentSimulationOptions> options)
        {
            _context = context;
            _clock = clock;
            _options = options.Value;
        }

        public async Task AdvanceAsync(string userId)
        {
            var orders = await _context.Orders
                .Where(o => o.UserId == userId && o.SimulateFulfillment && OpenStatuses.Contains(o.Status))
                .Include(o => o.OrderItems)
                .Include(o => o.StatusHistory)
                .Include(o => o.Shipments).ThenInclude(s => s.Events)
                .AsSplitQuery()
                .ToListAsync();
            if (orders.Count == 0)
            {
                return;
            }

            var now = _clock.GetUtcNow().UtcDateTime;
            foreach (var order in orders)
            {
                Advance(order, now);
            }
            try
            {
                await _context.SaveChangesAsync();
            }
            catch (DbUpdateConcurrencyException)
            {
                // A concurrent request advanced (or cancelled) the same order first; its write wins.
                _context.ChangeTracker.Clear();
            }
        }

        private void Advance(Order order, DateTime now)
        {
            var before = (order.Status, order.Shipments.Sum(s => s.Events.Count));
            AdvanceStages(order, now);
            if ((order.Status, order.Shipments.Sum(s => s.Events.Count)) != before)
            {
                order.Touch();
            }
        }

        private void AdvanceStages(Order order, DateTime now)
        {
            var processingAt = order.OrderDate + _options.ProcessingAfter;
            var shippedAt = order.OrderDate + _options.ShippedAfter;
            var outForDeliveryAt = order.OrderDate + _options.OutForDeliveryAfter;
            var deliveredAt = order.OrderDate + _options.DeliveredAfter;

            if (order.Status == OrderStatus.Placed && now >= processingAt)
            {
                SetStatus(order, OrderStatus.Processing, processingAt, "Preparing your order");
            }

            if (order.Status == OrderStatus.Processing && now >= shippedAt)
            {
                var shipment = new Shipment
                {
                    Carrier = Carrier,
                    TrackingNumber = $"SF{order.Id:D8}01",
                    Status = ShipmentStatus.InTransit,
                    ShippedAt = shippedAt,
                    EstimatedDelivery = deliveredAt,
                    Items = order.OrderItems.Select(i => new ShipmentItem { OrderItemId = i.Id, Quantity = i.Quantity }).ToList(),
                    Events =
                    {
                        new ShipmentEvent { OccurredAt = shippedAt, Status = ShipmentStatus.LabelCreated, Location = "Fulfillment center", Description = "Shipping label created" },
                        new ShipmentEvent { OccurredAt = shippedAt, Status = ShipmentStatus.InTransit, Location = "Fulfillment center", Description = "Picked up by carrier" },
                    },
                };
                order.Shipments.Add(shipment);
                SetStatus(order, OrderStatus.Shipped, shippedAt, $"Shipped with {Carrier}");
            }

            var parcel = order.Shipments.FirstOrDefault(s => s.Status is ShipmentStatus.InTransit or ShipmentStatus.OutForDelivery);
            if (order.Status == OrderStatus.Shipped && parcel != null)
            {
                if (parcel.Status == ShipmentStatus.InTransit && now >= outForDeliveryAt)
                {
                    parcel.Status = ShipmentStatus.OutForDelivery;
                    parcel.Events.Add(new ShipmentEvent { OccurredAt = outForDeliveryAt, Status = ShipmentStatus.OutForDelivery, Location = "Local depot", Description = "Out for delivery" });
                }
                if (parcel.Status == ShipmentStatus.OutForDelivery && now >= deliveredAt)
                {
                    parcel.Status = ShipmentStatus.Delivered;
                    parcel.DeliveredAt = deliveredAt;
                    parcel.Events.Add(new ShipmentEvent { OccurredAt = deliveredAt, Status = ShipmentStatus.Delivered, Location = "Front door", Description = "Delivered" });
                    SetStatus(order, OrderStatus.Delivered, deliveredAt, "Delivered");
                }
            }
        }

        private static void SetStatus(Order order, OrderStatus status, DateTime at, string note)
        {
            order.Status = status;
            order.StatusHistory.Add(new OrderStatusEvent { Status = status, OccurredAt = at, Note = note });
        }
    }
}
