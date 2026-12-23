using Microsoft.EntityFrameworkCore;

namespace ShoppingApp.Data.Worlds
{
    /// <summary>
    /// A shop that is identical every time, so recorded LLM conversations can be replayed against it: an
    /// empty database (ids start at 1 again) seeded with the catalog. The clock (Eval:FixedNow) and the
    /// customers' ids are fixed too; see EvalController.
    /// </summary>
    public static class FixedWorld
    {
        /// <summary>
        /// Deletes and recreates the whole database. Returns why it refused, or null when it is done:
        /// only a SQLite database that holds nothing but guest accounts may be wiped.
        /// </summary>
        public static async Task<string?> RecreateDatabaseAsync(ApplicationDbContext context)
        {
            if (!context.Database.IsSqlite())
            {
                return "Only a SQLite database can be wiped.";
            }
            if (await context.Users.AnyAsync(u => !u.IsGuest))
            {
                return "This database has registered users: point the fixed-world shop at a database of its own.";
            }

            await context.Database.EnsureDeletedAsync();
            await context.Database.EnsureCreatedAsync();
            await SeedData.InitializeAsync(context);
            context.ChangeTracker.Clear();
            return null;
        }
    }
}
