using ShoppingApp.Data;
using System.ComponentModel.DataAnnotations;
using System.ComponentModel.DataAnnotations.Schema;

namespace ShoppingApp.Models
{
    public class Order : Services.IIdempotentResource
    {
        [Required]
        public int Id { get; set; }

        [Required]
        [ForeignKey(nameof(User))]
        public string UserId { get; set; }

        public int AddressId { get; set; }

        /// <summary>When the order was placed (UTC for orders created since Phase 1).</summary>
        [Required]
        public DateTime OrderDate { get; set; }

        [Required]
        public decimal TotalPrice { get; set; }

        public OrderStatus Status { get; set; } = OrderStatus.Placed;

        /// <summary>
        /// Optimistic-concurrency token for the whole order aggregate (status, refunds, returns).
        /// Every write calls <see cref="Touch"/>; of two writers that read the same version, the second
        /// fails and is retried on fresh data (see Services.DbRetry). This stops, e.g., two concurrent
        /// refunds from together exceeding the order total.
        /// </summary>
        [ConcurrencyCheck]
        public int Version { get; set; }

        public void Touch() => Version++;

        /// <summary>
        /// True for orders placed through checkout while fulfillment simulation is on: they advance
        /// Placed → Processing → Shipped → Delivered on a timer. Seeded orders keep their scripted state.
        /// </summary>
        public bool SimulateFulfillment { get; set; }

        [MaxLength(64)]
        public string? IdempotencyKey { get; set; }

        [MaxLength(64)]
        public string? RequestFingerprint { get; set; }

        public List<OrderItem> OrderItems { get; set; }
        public List<OrderStatusEvent> StatusHistory { get; set; } = new();
        public List<Shipment> Shipments { get; set; } = new();
        public List<ReturnRequest> ReturnRequests { get; set; } = new();
        public List<Refund> Refunds { get; set; } = new();
        public ApplicationUser User { get; set; }
        public Address Address { get; set; }
    }

    /// <summary>One entry in an order's status timeline.</summary>
    public class OrderStatusEvent
    {
        public int Id { get; set; }
        public int OrderId { get; set; }
        public OrderStatus Status { get; set; }
        public DateTime OccurredAt { get; set; }

        [MaxLength(500)]
        public string? Note { get; set; }

        public Order? Order { get; set; }
    }
}
