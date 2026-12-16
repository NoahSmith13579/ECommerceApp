namespace ShoppingApp.Services
{
    /// <summary>
    /// The store's support policy as numbers. Services enforce these values, and the customer-facing
    /// documents in Policies/*.md must state the same values (checked by PolicyDocumentTests).
    /// Bound from the "ShopPolicy" configuration section; the defaults are the published policy.
    /// </summary>
    public class ShopPolicy
    {
        public const string SectionName = "ShopPolicy";

        /// <summary>Days after delivery during which items can be returned.</summary>
        public int ReturnWindowDays { get; set; } = 30;

        /// <summary>Categories that cannot be returned unless the item arrived damaged or was the wrong item.</summary>
        public string[] FinalSaleCategories { get; set; } = { "Beauty & Health" };

        /// <summary>Refunds up to this amount are issued immediately; larger ones wait for staff approval.</summary>
        public decimal RefundAutoApproveLimit { get; set; } = 50m;

        /// <summary>A parcel this many days past its estimated delivery date can be reported lost.</summary>
        public int LostPackageDaysAfterEstimate { get; set; } = 5;

        /// <summary>Business days a standard parcel takes to arrive.</summary>
        public int StandardDeliveryMinDays { get; set; } = 3;
        public int StandardDeliveryMaxDays { get; set; } = 7;

        /// <summary>True when an undelivered parcel is far enough past its estimate to be reported lost.</summary>
        public bool CanReportLost(Models.Shipment shipment, DateTime nowUtc) =>
            shipment.Status != Models.ShipmentStatus.Delivered &&
            shipment.EstimatedDelivery is DateTime eta &&
            nowUtc > eta.AddDays(LostPackageDaysAfterEstimate);
    }
}
