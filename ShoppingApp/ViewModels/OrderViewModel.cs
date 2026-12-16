using ShoppingApp.Models;
using System.ComponentModel.DataAnnotations;

namespace ShoppingApp.ViewModels
{
    public class OrderViewModel
    {
        public ShoppingCart? ShoppingCart { get; set; }
        public List<CartItem>? CartItems { get; set; }
        public List<Address>? Addresses { get; set; }
        [DataType(DataType.Date)]
        public DateTime? Date { get; set; }
        [Required]
        public int AddressId { get; set; }
        [Required]
        public decimal TotalPrice { get; set; }

        /// <summary>Generated when the checkout page renders, so a double submit places one order.</summary>
        public string? IdempotencyKey { get; set; }
    }
}
