using Microsoft.EntityFrameworkCore;
using ShoppingApp.Data;
using ShoppingApp.Models;

namespace ShoppingApp.Services
{
    /// <summary>
    /// Address book. Every method is scoped to a user id: addresses that belong to someone else
    /// behave as if they do not exist, and the owner can never be changed.
    /// </summary>
    public interface IAddressService
    {
        Task<List<Address>> GetAddressesAsync(string userId);
        Task<Address?> GetAddressAsync(string userId, int addressId);
        Task<Address> CreateAddressAsync(string userId, Address address);

        /// <summary>Copies the editable fields onto the user's address. Returns false if it is not the user's.</summary>
        Task<bool> UpdateAddressAsync(string userId, Address changes);
    }

    public class AddressService : IAddressService
    {
        private readonly ApplicationDbContext _context;

        public AddressService(ApplicationDbContext context)
        {
            _context = context;
        }

        public Task<List<Address>> GetAddressesAsync(string userId)
        {
            return _context.Addresses
                .Where(a => a.UserId == userId)
                .OrderBy(a => a.Id)
                .ToListAsync();
        }

        public Task<Address?> GetAddressAsync(string userId, int addressId)
        {
            return _context.Addresses.FirstOrDefaultAsync(a => a.Id == addressId && a.UserId == userId);
        }

        public async Task<Address> CreateAddressAsync(string userId, Address address)
        {
            address.Id = 0;
            address.UserId = userId;
            _context.Addresses.Add(address);
            await _context.SaveChangesAsync();
            return address;
        }

        public async Task<bool> UpdateAddressAsync(string userId, Address changes)
        {
            var address = await GetAddressAsync(userId, changes.Id);
            if (address == null)
            {
                return false;
            }

            address.Street = changes.Street;
            address.Street2 = changes.Street2;
            address.City = changes.City;
            address.Country = changes.Country;
            address.ZipCode = changes.ZipCode;
            await _context.SaveChangesAsync();
            return true;
        }
    }
}
