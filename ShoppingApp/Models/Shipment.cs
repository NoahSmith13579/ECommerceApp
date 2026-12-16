using System.ComponentModel.DataAnnotations;

namespace ShoppingApp.Models
{
    /// <summary>A parcel. An order can ship in several parcels (partial shipment).</summary>
    public class Shipment
    {
        public int Id { get; set; }
        public int OrderId { get; set; }

        [MaxLength(50)]
        public string Carrier { get; set; } = "";

        [MaxLength(50)]
        public string TrackingNumber { get; set; } = "";

        public ShipmentStatus Status { get; set; }
        public DateTime ShippedAt { get; set; }
        public DateTime? EstimatedDelivery { get; set; }
        public DateTime? DeliveredAt { get; set; }

        public List<ShipmentItem> Items { get; set; } = new();
        public List<ShipmentEvent> Events { get; set; } = new();
        public Order? Order { get; set; }
    }

    /// <summary>How many units of an order line are in a parcel.</summary>
    public class ShipmentItem
    {
        public int Id { get; set; }
        public int ShipmentId { get; set; }
        public int OrderItemId { get; set; }
        public int Quantity { get; set; }

        public Shipment? Shipment { get; set; }
        public OrderItem? OrderItem { get; set; }
    }

    /// <summary>A carrier scan.</summary>
    public class ShipmentEvent
    {
        public int Id { get; set; }
        public int ShipmentId { get; set; }
        public DateTime OccurredAt { get; set; }
        public ShipmentStatus Status { get; set; }

        [MaxLength(100)]
        public string Location { get; set; } = "";

        [MaxLength(300)]
        public string Description { get; set; } = "";

        public Shipment? Shipment { get; set; }
    }
}
