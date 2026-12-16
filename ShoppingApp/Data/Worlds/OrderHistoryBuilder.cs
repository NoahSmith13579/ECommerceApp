using System.Security.Cryptography;
using System.Text;
using Microsoft.EntityFrameworkCore;
using ShoppingApp.Models;

namespace ShoppingApp.Data.Worlds
{
    /// <summary>
    /// Builds scripted order histories for seed worlds (the demo account now; eval worlds later).
    /// Everything is relative to a fixed <c>now</c> and uses no randomness, so the same inputs always
    /// produce the same rows. Entities are added to the context; the caller saves.
    /// </summary>
    public class OrderHistoryBuilder
    {
        private readonly ApplicationDbContext _context;
        private readonly Dictionary<string, Product> _products;
        private int _shipmentCounter;

        private OrderHistoryBuilder(ApplicationDbContext context, Dictionary<string, Product> products, DateTime now)
        {
            _context = context;
            _products = products;
            Now = now;
        }

        public DateTime Now { get; }

        public static async Task<OrderHistoryBuilder> CreateAsync(ApplicationDbContext context, DateTime now)
        {
            var products = await context.Products.Include(p => p.Category).ToDictionaryAsync(p => p.Name);
            return new OrderHistoryBuilder(context, products, now);
        }

        public DateTime DaysAgo(double days) => Now.AddDays(-days);
        public DateTime HoursAgo(double hours) => Now.AddHours(-hours);

        public Order Place(string userId, Address address, DateTime placedAt, params (string Product, int Quantity)[] lines)
        {
            var items = lines.Select(l =>
            {
                var product = _products.TryGetValue(l.Product, out var p)
                    ? p
                    : throw new ArgumentException($"Unknown product '{l.Product}'", nameof(lines));
                return new OrderItem
                {
                    Product = product,
                    ProductID = product.Id,
                    UserID = userId,
                    ProductName = product.Name,
                    Quantity = l.Quantity,
                    ImgUrl = product.ImgUrl,
                    UnitPrice = product.Price,
                };
            }).ToList();

            var order = new Order
            {
                UserId = userId,
                Address = address,
                OrderDate = placedAt,
                TotalPrice = items.Sum(i => i.UnitPrice * i.Quantity),
                Status = OrderStatus.Placed,
                OrderItems = items,
                StatusHistory = { new OrderStatusEvent { Status = OrderStatus.Placed, OccurredAt = placedAt, Note = "Order placed" } },
            };
            _context.Orders.Add(order);
            return order;
        }

        public OrderHistoryBuilder Process(Order order, DateTime at, string note = "Preparing your order")
        {
            SetStatus(order, OrderStatus.Processing, at, note);
            return this;
        }

        /// <summary>Ships the given lines (product name, quantity), or everything not yet shipped when none are given.</summary>
        public Shipment Ship(Order order, DateTime at, DateTime estimatedDelivery, params (string Product, int Quantity)[] lines)
        {
            var shipment = new Shipment
            {
                Carrier = "ShipFast",
                TrackingNumber = TrackingNumber(order),
                Status = ShipmentStatus.InTransit,
                ShippedAt = at,
                EstimatedDelivery = estimatedDelivery,
                Events =
                {
                    new ShipmentEvent { OccurredAt = at, Status = ShipmentStatus.LabelCreated, Location = "Fulfillment center", Description = "Shipping label created" },
                    new ShipmentEvent { OccurredAt = at.AddHours(4), Status = ShipmentStatus.InTransit, Location = "Fulfillment center", Description = "Picked up by carrier" },
                },
            };

            if (lines.Length == 0)
            {
                foreach (var item in order.OrderItems)
                {
                    var remaining = item.Quantity - ShippedQuantity(order, item);
                    if (remaining > 0)
                        shipment.Items.Add(new ShipmentItem { OrderItem = item, Quantity = remaining });
                }
            }
            else
            {
                foreach (var (product, quantity) in lines)
                {
                    shipment.Items.Add(new ShipmentItem { OrderItem = order.OrderItems.Single(i => i.ProductName == product), Quantity = quantity });
                }
            }

            order.Shipments.Add(shipment);
            var fullyShipped = order.OrderItems.All(i => ShippedQuantity(order, i) >= i.Quantity);
            SetStatus(order, fullyShipped ? OrderStatus.Shipped : OrderStatus.PartiallyShipped, at,
                fullyShipped ? "Shipped with ShipFast" : "Part of your order has shipped");
            return shipment;
        }

        public OrderHistoryBuilder Scan(Shipment shipment, DateTime at, ShipmentStatus status, string location, string description)
        {
            shipment.Status = status;
            shipment.Events.Add(new ShipmentEvent { OccurredAt = at, Status = status, Location = location, Description = description });
            return this;
        }

        public OrderHistoryBuilder Deliver(Order order, Shipment shipment, DateTime at)
        {
            Scan(shipment, at.AddHours(-5), ShipmentStatus.OutForDelivery, "Local depot", "Out for delivery");
            Scan(shipment, at, ShipmentStatus.Delivered, "Front door", "Delivered");
            shipment.DeliveredAt = at;

            var allDelivered = order.OrderItems.All(i =>
                order.Shipments.Where(s => s.Status == ShipmentStatus.Delivered)
                    .SelectMany(s => s.Items).Where(si => si.OrderItem == i).Sum(si => si.Quantity) >= i.Quantity);
            if (allDelivered)
            {
                SetStatus(order, OrderStatus.Delivered, at, "Delivered");
            }
            return this;
        }

        public OrderHistoryBuilder Cancel(Order order, DateTime at, bool refund = true)
        {
            SetStatus(order, OrderStatus.Cancelled, at, "Cancelled by customer");
            if (refund)
            {
                order.Refunds.Add(new Refund
                {
                    Amount = order.TotalPrice,
                    Status = RefundStatus.Issued,
                    Reason = Services.OrderService.CancellationRefundReason,
                    Source = ActionSource.Customer,
                    CreatedAt = at,
                });
            }
            return this;
        }

        public ReturnRequest Return(Order order, DateTime at, ReturnReason reason, ReturnStatus status, string? comment,
            params (string Product, int Quantity)[] lines)
        {
            var request = new ReturnRequest
            {
                UserId = order.UserId,
                Status = status,
                Reason = reason,
                Comment = comment,
                Source = ActionSource.Customer,
                CreatedAt = at,
                Items = lines.Select(l => new ReturnItem
                {
                    OrderItem = order.OrderItems.Single(i => i.ProductName == l.Product),
                    Quantity = l.Quantity,
                }).ToList(),
            };
            order.ReturnRequests.Add(request);
            return request;
        }

        public Refund Refund(Order order, DateTime at, decimal amount, RefundStatus status, string reason, ReturnRequest? forReturn = null)
        {
            var refund = new Refund
            {
                Amount = amount,
                Status = status,
                Reason = reason,
                Source = ActionSource.Staff,
                CreatedAt = at,
                ReturnRequest = forReturn,
            };
            order.Refunds.Add(refund);
            if (forReturn != null && status == RefundStatus.Issued)
            {
                forReturn.Status = ReturnStatus.Refunded;
                forReturn.ResolvedAt = at;
            }
            return refund;
        }

        public SupportTicket Ticket(string userId, Order? order, DateTime at, string subject, string description,
            TicketStatus status = TicketStatus.Open, TicketPriority priority = TicketPriority.Normal)
        {
            var ticket = new SupportTicket
            {
                UserId = userId,
                Order = order,
                Subject = subject,
                Description = description,
                Status = status,
                Priority = priority,
                Source = ActionSource.Customer,
                CreatedAt = at,
                UpdatedAt = at,
            };
            _context.SupportTickets.Add(ticket);
            return ticket;
        }

        private static int ShippedQuantity(Order order, OrderItem item) =>
            order.Shipments.SelectMany(s => s.Items).Where(si => si.OrderItem == item).Sum(si => si.Quantity);

        private static void SetStatus(Order order, OrderStatus status, DateTime at, string note)
        {
            order.Status = status;
            order.StatusHistory.Add(new OrderStatusEvent { Status = status, OccurredAt = at, Note = note });
        }

        /// <summary>Deterministic, realistic-looking tracking number derived from the user, order date and parcel count.</summary>
        private string TrackingNumber(Order order)
        {
            _shipmentCounter++;
            var hash = SHA256.HashData(Encoding.UTF8.GetBytes($"{order.UserId}|{order.OrderDate:O}|{_shipmentCounter}"));
            var digits = BitConverter.ToUInt64(hash, 0) % 10_000_000_000UL;
            return $"SF{digits:D10}";
        }
    }
}
