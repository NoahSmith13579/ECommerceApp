using Microsoft.EntityFrameworkCore;
using ShoppingApp.Models;

namespace ShoppingApp.Data
{
    public static class SeedData
    {
        /// <summary>
        /// Seeds categories and products into an empty catalog. Safe to call on every startup.
        /// </summary>
        public static async Task InitializeAsync(ApplicationDbContext context)
        {
            if (await context.Products.AnyAsync())
            {
                return;
            }

            var beauty = new Category { Name = "Beauty & Health", Description = "For taking care of yourself" };
            var auto = new Category { Name = "Auto", Description = "Vehicle maintenance and supplies" };
            var apparel = new Category { Name = "Apparel", Description = "Clothes for every style" };
            var outdoors = new Category { Name = "Outdoors", Description = "Products for all outdoor hobbies" };
            var electronics = new Category { Name = "Electronics", Description = "The latest gadgets" };
            var homeGarden = new Category { Name = "Home & Garden", Description = "Tools for any DIY project" };
            var books = new Category { Name = "Books", Description = "Literature from around the world" };

            context.Categories.AddRange(beauty, auto, apparel, outdoors, electronics, homeGarden, books);

            context.Products.AddRange(
                new Product { Name = "Shampoo", Category = beauty, Price = 9.99m, Description = "Cleans hair", ImgUrl = "/Content/Images/pexels-karolina-grabowska-4465121.jpg" },
                new Product { Name = "Vitamin-D", Category = beauty, Price = 5.99m, Description = "Important for skin and bone health", ImgUrl = "/Content/Images/vitamin_bottle.jpg" },
                new Product { Name = "Air Freshener", Category = auto, Price = 4.99m, Description = "Keeps car smelling fresh", ImgUrl = "/Content/Images/air_freshener.jpg" },
                new Product { Name = "Motor Oil", Category = auto, Price = 16.49m, Description = "Long-lasting, high performance oil", ImgUrl = "/Content/Images/motor_oil.jpg" },
                new Product { Name = "Beanie", Category = apparel, Price = 11.00m, Description = "Keeps your head warm during the winter", ImgUrl = "/Content/Images/beanie.jpg" },
                new Product { Name = "T-Shirt", Category = apparel, Price = 7.00m, Description = "Casual everyday shirt", ImgUrl = "/Content/Images/t_shirt.jpg" },
                new Product { Name = "Hiking Shoes", Category = outdoors, Price = 60.00m, Description = "Comfortable shoes for hiking", ImgUrl = "/Content/Images/hiking_shoes.jpg" },
                new Product { Name = "Frisbee", Category = outdoors, Price = 10.50m, Description = "Perfect fun for a sunny day", ImgUrl = "/Content/Images/frisbee.jpg" },
                new Product { Name = "Tablet", Category = electronics, Price = 90.00m, Description = "Productivity on the go", ImgUrl = "/Content/Images/tablet.jpg" },
                new Product { Name = "Digital Camera", Category = electronics, Price = 70.00m, Description = "High resolution pictures", ImgUrl = "/Content/Images/digital_camera.jpg" },
                new Product { Name = "Potting Soil", Category = homeGarden, Price = 9.99m, Description = "Makes plants grow fast", ImgUrl = "/Content/Images/potting_soil.jpg" },
                new Product { Name = "Coffee Maker", Category = homeGarden, Price = 49.99m, Description = "High quality and convenient", ImgUrl = "/Content/Images/coffee_maker.jpg" },
                new Product { Name = "Cat in the Hat", Category = books, Price = 5.29m, Description = "By Doctor Seuss", ImgUrl = "/Content/Images/The_Cat_in_the_Hat.png" },
                new Product { Name = "The Stranger", Category = books, Price = 11.59m, Description = "By Albert Camus", ImgUrl = "/Content/Images/the_stranger.jpg" });

            await context.SaveChangesAsync();
        }
    }
}
