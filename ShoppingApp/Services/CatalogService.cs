using Microsoft.EntityFrameworkCore;
using ShoppingApp.Data;
using ShoppingApp.Helper;
using ShoppingApp.Models;

namespace ShoppingApp.Services
{
    /// <summary>Read-only product catalog.</summary>
    public interface ICatalogService
    {
        /// <summary>Products whose name contains searchString (if given) in categoryId (if given), by id.</summary>
        Task<PagedList<Product>> SearchProductsAsync(string? searchString, int? categoryId, int page, int pageSize);
        Task<List<Category>> GetCategoriesAsync();
    }

    public class CatalogService : ICatalogService
    {
        private readonly ApplicationDbContext _context;

        public CatalogService(ApplicationDbContext context)
        {
            _context = context;
        }

        public Task<PagedList<Product>> SearchProductsAsync(string? searchString, int? categoryId, int page, int pageSize)
        {
            IQueryable<Product> query = _context.Products;

            if (!string.IsNullOrWhiteSpace(searchString))
            {
                query = query.Where(p => p.Name.Contains(searchString));
            }
            if (categoryId != null)
            {
                query = query.Where(p => p.CategoryId == categoryId);
            }

            return PagedList<Product>.ToPagedListAsync(query.OrderBy(p => p.Id), page, pageSize);
        }

        public Task<List<Category>> GetCategoriesAsync()
        {
            return _context.Categories.OrderBy(c => c.Id).ToListAsync();
        }
    }
}
