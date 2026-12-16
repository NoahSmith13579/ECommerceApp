using System.ComponentModel.DataAnnotations;

namespace ShoppingApp.Models
{
    /// <summary>A case for a human. Created by the customer, or by the agent when it escalates.</summary>
    public class SupportTicket : Services.IIdempotentResource
    {
        public int Id { get; set; }

        [MaxLength(450)]
        public string UserId { get; set; } = "";

        public int? OrderId { get; set; }

        [Required]
        [MaxLength(150)]
        public string Subject { get; set; } = "";

        [Required]
        [MaxLength(4000)]
        public string Description { get; set; } = "";

        public TicketStatus Status { get; set; }
        public TicketPriority Priority { get; set; }
        public ActionSource Source { get; set; }
        public DateTime CreatedAt { get; set; }
        public DateTime UpdatedAt { get; set; }

        [MaxLength(64)]
        public string? IdempotencyKey { get; set; }

        [MaxLength(64)]
        public string? RequestFingerprint { get; set; }

        public Order? Order { get; set; }
    }
}
