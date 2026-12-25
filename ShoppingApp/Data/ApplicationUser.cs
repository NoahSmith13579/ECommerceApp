using Microsoft.AspNetCore.Identity;
using ShoppingApp.Models;

namespace ShoppingApp.Data
{
    public class ApplicationUser : IdentityUser
    {
        /// <summary>Throwaway demo account created by "Try the demo"; deleted after it expires.</summary>
        public bool IsGuest { get; set; }

        public DateTime CreatedAt { get; set; }

        public List<Address> Addresses { get; set; }
        public ShoppingCart ShoppingCart { get; set; }
        public List<Order> Orders { get; set; }
    }
}
