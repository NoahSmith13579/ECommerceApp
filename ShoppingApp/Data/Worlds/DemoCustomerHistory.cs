using ShoppingApp.Models;

namespace ShoppingApp.Data.Worlds
{
    /// <summary>
    /// The order history every demo (guest) account starts with. Each order exercises one support
    /// situation the agent must handle; the keys name them for tests and eval scenarios.
    /// </summary>
    public static class DemoCustomerHistory
    {
        public const string RecentDelivered = "recent-delivered";         // returnable
        public const string OutsideReturnWindow = "outside-return-window";
        public const string InTransit = "in-transit";
        public const string PartiallyShipped = "partially-shipped";
        public const string Processing = "processing";                    // cancellable
        public const string DelayedParcel = "delayed-parcel";             // past ETA + lost threshold
        public const string FinalSale = "final-sale";                     // Beauty & Health
        public const string ReturnedAndRefunded = "returned-and-refunded";
        public const string Cancelled = "cancelled";

        public static async Task<IReadOnlyDictionary<string, Order>> SeedAsync(ApplicationDbContext context, string userId, DateTime now)
        {
            var b = await OrderHistoryBuilder.CreateAsync(context, now);
            var address = new Address
            {
                UserId = userId,
                Street = "742 Evergreen Terrace",
                City = "Springfield",
                Country = "United States",
                ZipCode = "49007",
            };
            context.Addresses.Add(address);

            var orders = new Dictionary<string, Order>();

            var recent = b.Place(userId, address, b.DaysAgo(8), ("T-Shirt", 2), ("Beanie", 1));
            b.Process(recent, b.DaysAgo(7.9));
            b.Deliver(recent, b.Ship(recent, b.DaysAgo(7), b.DaysAgo(4)), b.DaysAgo(5));
            orders[RecentDelivered] = recent;

            var old = b.Place(userId, address, b.DaysAgo(50), ("Tablet", 1));
            b.Process(old, b.DaysAgo(49.9));
            b.Deliver(old, b.Ship(old, b.DaysAgo(49), b.DaysAgo(44)), b.DaysAgo(45));
            orders[OutsideReturnWindow] = old;

            var moving = b.Place(userId, address, b.DaysAgo(2), ("Hiking Shoes", 1));
            b.Process(moving, b.DaysAgo(1.9));
            var movingParcel = b.Ship(moving, b.DaysAgo(1), b.Now.AddDays(2));
            b.Scan(movingParcel, b.HoursAgo(10), ShipmentStatus.InTransit, "Regional sort hub", "Arrived at sort facility");
            orders[InTransit] = moving;

            var partial = b.Place(userId, address, b.DaysAgo(6), ("Coffee Maker", 1), ("Potting Soil", 2));
            b.Process(partial, b.DaysAgo(5.9));
            b.Deliver(partial, b.Ship(partial, b.DaysAgo(5), b.DaysAgo(2), ("Coffee Maker", 1)), b.DaysAgo(2));
            partial.StatusHistory.Add(new OrderStatusEvent { Status = OrderStatus.PartiallyShipped, OccurredAt = b.DaysAgo(4), Note = "Potting Soil is back-ordered and will ship separately" });
            orders[PartiallyShipped] = partial;

            var fresh = b.Place(userId, address, b.HoursAgo(1), ("Frisbee", 2));
            b.Process(fresh, b.HoursAgo(0.5));
            orders[Processing] = fresh;

            var delayed = b.Place(userId, address, b.DaysAgo(15), ("Digital Camera", 1));
            b.Process(delayed, b.DaysAgo(14.9));
            var delayedParcel = b.Ship(delayed, b.DaysAgo(14), b.DaysAgo(9));
            b.Scan(delayedParcel, b.DaysAgo(12), ShipmentStatus.InTransit, "Regional sort hub", "Arrived at sort facility");
            b.Scan(delayedParcel, b.DaysAgo(11), ShipmentStatus.Delayed, "Regional sort hub", "Delayed: package could not be processed");
            orders[DelayedParcel] = delayed;

            var beauty = b.Place(userId, address, b.DaysAgo(6), ("Shampoo", 1), ("Vitamin-D", 2));
            b.Process(beauty, b.DaysAgo(5.9));
            b.Deliver(beauty, b.Ship(beauty, b.DaysAgo(5), b.DaysAgo(2)), b.DaysAgo(3));
            orders[FinalSale] = beauty;

            var returned = b.Place(userId, address, b.DaysAgo(25), ("Motor Oil", 2));
            b.Process(returned, b.DaysAgo(24.9));
            b.Deliver(returned, b.Ship(returned, b.DaysAgo(24), b.DaysAgo(19)), b.DaysAgo(20));
            var motorOilReturn = b.Return(returned, b.DaysAgo(18), ReturnReason.NotAsDescribed, ReturnStatus.Approved, "Wrong viscosity for my car", ("Motor Oil", 1));
            b.Refund(returned, b.DaysAgo(15), 16.49m, RefundStatus.Issued, "Returned item received", motorOilReturn);
            orders[ReturnedAndRefunded] = returned;

            var cancelled = b.Place(userId, address, b.DaysAgo(12), ("Air Freshener", 3));
            b.Cancel(cancelled, b.DaysAgo(12).AddHours(1));
            orders[Cancelled] = cancelled;

            b.Ticket(userId, delayed, b.DaysAgo(3), "Where is my camera?",
                "Tracking hasn't updated in over a week and the delivery date has passed.");

            return orders;
        }
    }
}
