using Microsoft.EntityFrameworkCore;
using ShoppingApp.Data;
using ShoppingApp.Models;

namespace ShoppingApp.Services
{
    /// <summary>
    /// Cart operations. Every method is scoped to a user id: a user can only read or change
    /// items in their own cart.
    /// </summary>
    public interface IShoppingCartService
    {
        /// <summary>Returns the user's cart with its items, creating an empty cart if none exists.</summary>
        Task<ShoppingCart> GetShoppingCartAsync(string userId);

        /// <summary>Adds one unit of a product. Returns false if the product does not exist.</summary>
        Task<bool> AddItem(string userId, int productId);

        /// <summary>Removes one unit of a product, deleting the line when it reaches zero.</summary>
        Task RemoveItem(string userId, int productId);

        /// <summary>Changes a cart line's quantity by delta. Returns false if the line is not in the user's cart.</summary>
        Task<bool> ChangeItemQuantityAsync(string userId, string cartItemId, int delta);

        /// <summary>Deletes a cart line. Returns false if the line is not in the user's cart.</summary>
        Task<bool> RemoveCartItemAsync(string userId, string cartItemId);

        int CountItemsInCart(ShoppingCart cart);
        decimal TotalPriceOfCart(ShoppingCart cart);
    }

    public class ShoppingCartService : IShoppingCartService
    {
        private readonly ApplicationDbContext _context;

        public ShoppingCartService(ApplicationDbContext context)
        {
            _context = context;
        }

        public async Task<ShoppingCart> GetShoppingCartAsync(string userId)
        {
            var cart = await _context.ShoppingCarts
                .Include(c => c.CartItems)
                .FirstOrDefaultAsync(c => c.UserId == userId);

            if (cart == null)
            {
                cart = new ShoppingCart
                {
                    Id = Guid.NewGuid().ToString(),
                    UserId = userId,
                    CartItems = new List<CartItem>(),
                };
                _context.ShoppingCarts.Add(cart);
                await _context.SaveChangesAsync();
            }

            return cart;
        }

        public async Task<bool> AddItem(string userId, int productId)
        {
            var product = await _context.Products.FindAsync(productId);
            if (product == null)
            {
                return false;
            }

            var cart = await GetShoppingCartAsync(userId);
            var existing = cart.CartItems.FirstOrDefault(i => i.ProductId == productId);

            if (existing != null)
            {
                existing.Quantity++;
            }
            else
            {
                cart.CartItems.Add(new CartItem
                {
                    CartItemId = Guid.NewGuid().ToString(),
                    ShoppingCartId = cart.Id,
                    ProductId = productId,
                    Quantity = 1,
                    ImgUrl = product.ImgUrl,
                    Name = product.Name,
                    UnitPrice = product.Price,
                });
            }

            await _context.SaveChangesAsync();
            return true;
        }

        public async Task RemoveItem(string userId, int productId)
        {
            var cart = await GetShoppingCartAsync(userId);
            var item = cart.CartItems.FirstOrDefault(i => i.ProductId == productId);
            if (item == null)
            {
                return;
            }

            await ApplyQuantityChangeAsync(item, -1);
        }

        public async Task<bool> ChangeItemQuantityAsync(string userId, string cartItemId, int delta)
        {
            var item = await FindUserCartItemAsync(userId, cartItemId);
            if (item == null)
            {
                return false;
            }

            await ApplyQuantityChangeAsync(item, delta);
            return true;
        }

        public async Task<bool> RemoveCartItemAsync(string userId, string cartItemId)
        {
            var item = await FindUserCartItemAsync(userId, cartItemId);
            if (item == null)
            {
                return false;
            }

            _context.ShoppingCartItems.Remove(item);
            await _context.SaveChangesAsync();
            return true;
        }

        public int CountItemsInCart(ShoppingCart cart)
        {
            return cart.CartItems?.Sum(i => i.Quantity) ?? 0;
        }

        public decimal TotalPriceOfCart(ShoppingCart cart)
        {
            return cart.CartItems?.Sum(i => i.UnitPrice * i.Quantity) ?? 0m;
        }

        private Task<CartItem?> FindUserCartItemAsync(string userId, string cartItemId)
        {
            return _context.ShoppingCartItems
                .FirstOrDefaultAsync(i => i.CartItemId == cartItemId && i.ShoppingCart.UserId == userId);
        }

        private async Task ApplyQuantityChangeAsync(CartItem item, int delta)
        {
            item.Quantity += delta;
            if (item.Quantity <= 0)
            {
                _context.ShoppingCartItems.Remove(item);
            }
            await _context.SaveChangesAsync();
        }
    }
}
