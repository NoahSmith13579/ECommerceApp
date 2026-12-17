using System.ComponentModel.DataAnnotations;
using ShoppingApp.Models;
using ShoppingApp.Services;

namespace ShoppingApp.Api
{
    // What the agent API sends and receives. Kept apart from the EF entities so the agent's view of
    // the data (the tool contract) only changes on purpose. Enums travel as their member names.

    public record OrderSummaryDto(int Id, DateTime PlacedAt, OrderStatus Status, decimal Total, IReadOnlyList<OrderLineSummaryDto> Items)
    {
        public static OrderSummaryDto From(Order o) => new(o.Id, o.OrderDate, o.Status, o.TotalPrice,
            o.OrderItems.OrderBy(i => i.Id).Select(i => new OrderLineSummaryDto(i.Id, i.ProductName, i.Quantity)).ToList());
    }

    public record OrderLineSummaryDto(int OrderItemId, string ProductName, int Quantity);

    public record OrderListDto(int Page, int PageSize, int TotalCount, int TotalPages, IReadOnlyList<OrderSummaryDto> Orders);

    /// <param name="Refundable">The most that can still be refunded on the order.</param>
    /// <param name="CanCancel">True while the order has not shipped.</param>
    public record OrderDetailDto(
        int Id,
        DateTime PlacedAt,
        OrderStatus Status,
        decimal Total,
        decimal Refundable,
        bool CanCancel,
        AddressDto? ShippingAddress,
        IReadOnlyList<OrderLineDto> Items,
        IReadOnlyList<StatusEventDto> StatusHistory,
        IReadOnlyList<ShipmentDto> Shipments,
        IReadOnlyList<ReturnDto> Returns,
        IReadOnlyList<RefundDto> Refunds)
    {
        public static OrderDetailDto From(Order o, ShopPolicy policy, DateTime nowUtc) => new(
            o.Id, o.OrderDate, o.Status, o.TotalPrice,
            RefundService.RefundableAmount(o),
            OrderService.IsCancellable(o),
            o.Address == null ? null : new AddressDto(o.Address.Street, o.Address.City, o.Address.ZipCode, o.Address.Country),
            o.OrderItems.OrderBy(i => i.Id)
                .Select(i => new OrderLineDto(i.Id, i.ProductID, i.ProductName, i.Product?.Category?.Name, i.Quantity, i.UnitPrice))
                .ToList(),
            o.StatusHistory.OrderBy(e => e.OccurredAt).ThenBy(e => e.Id)
                .Select(e => new StatusEventDto(e.Status, e.OccurredAt, e.Note))
                .ToList(),
            o.Shipments.OrderBy(s => s.ShippedAt).ThenBy(s => s.Id).Select(s => ShipmentDto.From(s, policy, nowUtc)).ToList(),
            o.ReturnRequests.OrderBy(r => r.CreatedAt).ThenBy(r => r.Id).Select(ReturnDto.From).ToList(),
            o.Refunds.OrderBy(r => r.CreatedAt).ThenBy(r => r.Id).Select(RefundDto.From).ToList());
    }

    public record AddressDto(string Street, string City, string ZipCode, string Country);

    public record OrderLineDto(int OrderItemId, int ProductId, string ProductName, string? Category, int Quantity, decimal UnitPrice);

    public record StatusEventDto(OrderStatus Status, DateTime At, string? Note);

    /// <param name="CanReportLost">True when the parcel is far enough past its estimate to be reported lost.</param>
    public record ShipmentDto(
        int Id,
        string Carrier,
        string TrackingNumber,
        ShipmentStatus Status,
        DateTime ShippedAt,
        DateTime? EstimatedDelivery,
        DateTime? DeliveredAt,
        bool CanReportLost,
        IReadOnlyList<ItemQuantityDto> Items,
        IReadOnlyList<ShipmentEventDto> Events)
    {
        public static ShipmentDto From(Shipment s, ShopPolicy policy, DateTime nowUtc) => new(
            s.Id, s.Carrier, s.TrackingNumber, s.Status, s.ShippedAt, s.EstimatedDelivery, s.DeliveredAt,
            policy.CanReportLost(s, nowUtc),
            s.Items.OrderBy(i => i.OrderItemId).Select(i => new ItemQuantityDto(i.OrderItemId, i.Quantity)).ToList(),
            s.Events.OrderBy(e => e.OccurredAt).ThenBy(e => e.Id)
                .Select(e => new ShipmentEventDto(e.OccurredAt, e.Status, e.Location, e.Description))
                .ToList());
    }

    public record ItemQuantityDto(int OrderItemId, int Quantity);

    public record ShipmentEventDto(DateTime At, ShipmentStatus Status, string Location, string Description);

    public record ReturnDto(int Id, int OrderId, ReturnStatus Status, ReturnReason Reason, string? Comment, ActionSource Source,
        DateTime CreatedAt, DateTime? ResolvedAt, IReadOnlyList<ItemQuantityDto> Items)
    {
        public static ReturnDto From(ReturnRequest r) => new(r.Id, r.OrderId, r.Status, r.Reason, r.Comment, r.Source,
            r.CreatedAt, r.ResolvedAt, r.Items.OrderBy(i => i.OrderItemId).Select(i => new ItemQuantityDto(i.OrderItemId, i.Quantity)).ToList());
    }

    public record RefundDto(int Id, int OrderId, int? ReturnId, decimal Amount, RefundStatus Status, string Reason, ActionSource Source, DateTime CreatedAt)
    {
        public static RefundDto From(Refund r) => new(r.Id, r.OrderId, r.ReturnRequestId, r.Amount, r.Status, r.Reason, r.Source, r.CreatedAt);
    }

    public record TicketDto(int Id, int? OrderId, string Subject, string Description, TicketStatus Status, TicketPriority Priority,
        ActionSource Source, DateTime CreatedAt, DateTime UpdatedAt)
    {
        public static TicketDto From(SupportTicket t) => new(t.Id, t.OrderId, t.Subject, t.Description, t.Status, t.Priority,
            t.Source, t.CreatedAt, t.UpdatedAt);
    }

    public record PolicySummaryDto(string Slug, string Title);

    public record PolicyDto(string Slug, string Title, string Markdown);

    // Results of actions. Replayed is true when the Idempotency-Key matched an earlier call.

    /// <param name="AlreadyCancelled">The order was cancelled before this call; Refund is the original one.</param>
    public record CancelOrderResponse(OrderStatus Status, bool AlreadyCancelled, RefundDto? Refund);

    public record CreateReturnResponse(ReturnDto Return, bool Replayed);

    /// <param name="RefundableBefore">What could be refunded on the order just before this refund.</param>
    public record RefundResponse(RefundDto Refund, decimal RefundableBefore, bool Replayed);

    public record CreateTicketResponse(TicketDto Ticket, bool Replayed);

    // Requests.

    public record CancelOrderRequest([MaxLength(500)] string? Note);

    public record CreateReturnRequest(
        [Required, MinLength(1)] List<ReturnLineRequest> Items,
        [Required] ReturnReason? Reason,
        [MaxLength(1000)] string? Comment);

    public record RefundRequest(
        [Required] decimal? Amount,
        [Required, MaxLength(500)] string Reason,
        int? ReturnId);

    public record CreateTicketRequest(
        [Required, MaxLength(150)] string Subject,
        [Required, MaxLength(4000)] string Description,
        int? OrderId,
        TicketPriority Priority = TicketPriority.Normal);
}
