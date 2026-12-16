using Microsoft.Data.SqlClient;
using Microsoft.EntityFrameworkCore;

namespace ShoppingApp.Data
{
    public enum DatabaseProvider
    {
        SqlServer,
        Sqlite,
    }

    public static class DatabaseSetup
    {
        /// <summary>
        /// Reads "Database:Provider" (SqlServer | Sqlite). SQL Server is the default and is what
        /// production on Azure uses; SQLite is for local development, tests and evals.
        /// </summary>
        public static DatabaseProvider GetDatabaseProvider(this IConfiguration configuration)
        {
            var value = configuration["Database:Provider"];
            if (string.IsNullOrWhiteSpace(value))
            {
                return DatabaseProvider.SqlServer;
            }
            return Enum.Parse<DatabaseProvider>(value, ignoreCase: true);
        }

        public static IServiceCollection AddApplicationDatabase(this IServiceCollection services, IConfiguration configuration)
        {
            // Migrations exist for SQL Server only, so `dotnet ef` always targets SQL Server,
            // even when the current environment (e.g. Development) runs on SQLite.
            var provider = EF.IsDesignTime ? DatabaseProvider.SqlServer : configuration.GetDatabaseProvider();
            var connectionString = configuration.GetConnectionString("DefaultConnection")
                ?? throw new InvalidOperationException("Connection string 'DefaultConnection' not found.");

            services.AddDbContext<ApplicationDbContext>(options =>
            {
                if (provider == DatabaseProvider.Sqlite)
                {
                    options.UseSqlite(connectionString);
                }
                else
                {
                    options.UseSqlServer(connectionString, sqlOptions =>
                    {
                        sqlOptions.CommandTimeout(180);
                        sqlOptions.EnableRetryOnFailure(
                            maxRetryCount: 5,
                            maxRetryDelay: TimeSpan.FromSeconds(10),
                            errorNumbersToAdd: null);
                    });
                }
            });

            return services;
        }
    }

    public static class DatabaseInitializer
    {
        /// <summary>
        /// Brings the schema up to date and seeds the catalog.
        /// SQL Server uses EF migrations. SQLite databases are disposable (local/test/eval),
        /// so their schema is created straight from the model.
        /// </summary>
        public static async Task InitializeAsync(IServiceProvider services)
        {
            using var scope = services.CreateScope();
            var context = scope.ServiceProvider.GetRequiredService<ApplicationDbContext>();
            var logger = scope.ServiceProvider.GetRequiredService<ILogger<ApplicationDbContext>>();

            const int maxAttempts = 5;
            for (int attempt = 1; attempt <= maxAttempts; attempt++)
            {
                try
                {
                    if (context.Database.IsSqlite())
                    {
                        await context.Database.EnsureCreatedAsync();
                    }
                    else
                    {
                        await context.Database.MigrateAsync();
                    }

                    await SeedData.InitializeAsync(context);
                    return;
                }
                catch (SqlException ex) when (attempt < maxAttempts)
                {
                    logger.LogWarning(ex, "Database not reachable (attempt {Attempt}/{Max}); retrying", attempt, maxAttempts);
                    await Task.Delay(TimeSpan.FromSeconds(10));
                }
            }
        }
    }
}
