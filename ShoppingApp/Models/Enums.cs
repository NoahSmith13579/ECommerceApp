using System.ComponentModel.DataAnnotations;

namespace ShoppingApp.Models
{
    // Enums are stored as strings (see ApplicationDbContext) so the database, the agent API and
    // eval fixtures all read the same words. Only append new members; never rename existing ones.

    public enum OrderStatus
    {
        Placed,
        Processing,
        PartiallyShipped,
        Shipped,
        Delivered,
        Cancelled,
    }

    public enum ShipmentStatus
    {
        LabelCreated,
        InTransit,
        OutForDelivery,
        Delivered,
        Delayed,
        Lost,
    }

    public enum ReturnStatus
    {
        Requested,
        Approved,
        Rejected,
        Received,
        Refunded,
        Cancelled,
    }

    public enum ReturnReason
    {
        [Display(Name = "Arrived damaged")]
        Damaged,
        [Display(Name = "Wrong item")]
        WrongItem,
        [Display(Name = "Not as described")]
        NotAsDescribed,
        [Display(Name = "No longer needed")]
        NoLongerNeeded,
        [Display(Name = "Other")]
        Other,
    }

    public enum RefundStatus
    {
        /// <summary>Above the auto-approve limit: waits for a staff member.</summary>
        PendingApproval,
        Issued,
        Rejected,
    }

    /// <summary>Who initiated an action: used for audit and for grading the agent in evals.</summary>
    public enum ActionSource
    {
        Customer,
        Agent,
        Staff,
        System,
    }

    public enum TicketStatus
    {
        Open,
        InProgress,
        Resolved,
    }

    public enum TicketPriority
    {
        Low,
        Normal,
        High,
    }
}
