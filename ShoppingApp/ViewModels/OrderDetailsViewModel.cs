using ShoppingApp.Models;
using ShoppingApp.Services;

namespace ShoppingApp.ViewModels
{
    public class OrderDetailsViewModel
    {
        public required Order Order { get; init; }
        public required ReturnEligibility Eligibility { get; init; }
        public required bool CanCancel { get; init; }
        public required decimal RefundableAmount { get; init; }
        /// <summary>Shipments far enough past their estimate to be reported lost.</summary>
        public required IReadOnlySet<int> OverdueShipmentIds { get; init; }
        public required ShopPolicy Policy { get; init; }
    }

    public class ReturnLineInput
    {
        public int OrderItemId { get; set; }
        public int Quantity { get; set; }
    }

    public class ReturnRequestViewModel
    {
        public int OrderId { get; set; }
        public ReturnReason Reason { get; set; } = ReturnReason.NoLongerNeeded;
        public string? Comment { get; set; }
        public List<ReturnLineInput> Lines { get; set; } = new();
        /// <summary>Generated when the form is rendered so a double submit creates one return.</summary>
        public string? IdempotencyKey { get; set; }

        /// <summary>For display only; rebuilt on every request.</summary>
        public ReturnEligibility? Eligibility { get; set; }
    }

    public class SupportTicketViewModel
    {
        public string Subject { get; set; } = "";
        public string Description { get; set; } = "";
        public int? OrderId { get; set; }
        public string? IdempotencyKey { get; set; }

        /// <summary>For the order picker; rebuilt on every request.</summary>
        public List<Order> Orders { get; set; } = new();
    }
}
