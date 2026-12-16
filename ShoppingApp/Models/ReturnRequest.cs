using System.ComponentModel.DataAnnotations;

namespace ShoppingApp.Models
{
    public class ReturnRequest : Services.IIdempotentResource
    {
        public int Id { get; set; }
        public int OrderId { get; set; }

        [MaxLength(450)]
        public string UserId { get; set; } = "";

        public ReturnStatus Status { get; set; }
        public ReturnReason Reason { get; set; }

        [MaxLength(1000)]
        public string? Comment { get; set; }

        public ActionSource Source { get; set; }
        public DateTime CreatedAt { get; set; }
        public DateTime? ResolvedAt { get; set; }

        [MaxLength(64)]
        public string? IdempotencyKey { get; set; }

        [MaxLength(64)]
        public string? RequestFingerprint { get; set; }

        public List<ReturnItem> Items { get; set; } = new();
        public Order? Order { get; set; }
    }

    public class ReturnItem
    {
        public int Id { get; set; }
        public int ReturnRequestId { get; set; }
        public int OrderItemId { get; set; }
        public int Quantity { get; set; }

        public ReturnRequest? ReturnRequest { get; set; }
        public OrderItem? OrderItem { get; set; }
    }

    public class Refund : Services.IIdempotentResource
    {
        public int Id { get; set; }
        public int OrderId { get; set; }
        public int? ReturnRequestId { get; set; }
        public decimal Amount { get; set; }
        public RefundStatus Status { get; set; }

        [MaxLength(500)]
        public string Reason { get; set; } = "";

        public ActionSource Source { get; set; }
        public DateTime CreatedAt { get; set; }

        [MaxLength(64)]
        public string? IdempotencyKey { get; set; }

        [MaxLength(64)]
        public string? RequestFingerprint { get; set; }

        public Order? Order { get; set; }
        public ReturnRequest? ReturnRequest { get; set; }
    }
}
