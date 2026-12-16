using Microsoft.EntityFrameworkCore;
using ShoppingApp.Data;
using ShoppingApp.Helper;
using ShoppingApp.Models;

namespace ShoppingApp.Services
{
    public enum PlaceOrderError
    {
        None,
        EmptyCart,
        InvalidAddress,
    }

    public record PlaceOrderResult(Order? Order, PlaceOrderError Error)
    {
        public bool Succeeded => Error == PlaceOrderError.None;
    }

    /// <summary>
    /// Order queries and checkout. Every method is scoped to a user id: orders and addresses that
    /// belong to someone else behave as if they do not exist.
    /// </summary>
    public interface IOrderService
    {
        Task<PagedList<Order>> GetOrdersAsync(string userId, int page, int pageSize);

        /// <summary>Returns the order with items and address, or null if it does not exist or is not the user's.</summary>
        Task<Order?> GetOrderAsync(string userId, int orderId);

        /// <summary>Turns the user's cart into an order shipped to one of the user's addresses, then empties the cart.</summary>
        Task<PlaceOrderResult> PlaceOrderAsync(string userId, int addressId);
    }

    public class OrderService : IOrderService
    {
        private readonly ApplicationDbContext _context;
        private readonly IShoppingCartService _cartService;
        private readonly TimeProvider _clock;

        public OrderService(ApplicationDbContext context, IShoppingCartService cartService, TimeProvider? clock = null)
        {
            _context = context;
            _cartService = cartService;
            _clock = clock ?? TimeProvider.System;
        }

        public Task<PagedList<Order>> GetOrdersAsync(string userId, int page, int pageSize)
        {
            var query = _context.Orders
                .Where(o => o.UserId == userId)
                .OrderByDescending(o => o.OrderDate)
                .ThenByDescending(o => o.Id)
                .Include(o => o.OrderItems);

            return PagedList<Order>.ToPagedListAsync(query, page, pageSize);
        }

        public Task<Order?> GetOrderAsync(string userId, int orderId)
        {
            return _context.Orders
                .Where(o => o.Id == orderId && o.UserId == userId)
                .Include(o => o.OrderItems)
                .Include(o => o.Address)
                .FirstOrDefaultAsync();
        }

        public async Task<PlaceOrderResult> PlaceOrderAsync(string userId, int addressId)
        {
            var addressIsUsers = await _context.Addresses
                .AnyAsync(a => a.Id == addressId && a.UserId == userId);
            if (!addressIsUsers)
            {
                return new PlaceOrderResult(null, PlaceOrderError.InvalidAddress);
            }

            var cart = await _cartService.GetShoppingCartAsync(userId);
            var cartItems = cart.CartItems.ToList();
            if (cartItems.Count == 0)
            {
                return new PlaceOrderResult(null, PlaceOrderError.EmptyCart);
            }

            var order = new Order
            {
                UserId = userId,
                AddressId = addressId,
                OrderDate = _clock.GetLocalNow().DateTime,
                TotalPrice = _cartService.TotalPriceOfCart(cart),
                OrderItems = cartItems.Select(item => new OrderItem
                {
                    ProductID = item.ProductId,
                    UserID = userId,
                    ProductName = item.Name,
                    Quantity = item.Quantity,
                    ImgUrl = item.ImgUrl,
                    UnitPrice = item.UnitPrice,
                }).ToList(),
            };

            // One SaveChanges: the order, its items and the emptied cart commit together.
            _context.Orders.Add(order);
            _context.ShoppingCartItems.RemoveRange(cartItems);
            await _context.SaveChangesAsync();

            return new PlaceOrderResult(order, PlaceOrderError.None);
        }
    }
}
