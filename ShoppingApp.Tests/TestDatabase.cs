using Microsoft.Data.Sqlite;
using Microsoft.EntityFrameworkCore;
using ShoppingApp.Data;
using ShoppingApp.Models;

namespace ShoppingApp.Tests;

/// <summary>
/// An in-memory SQLite database that lives as long as this object. Each test gets a fresh one.
/// </summary>
public sealed class TestDatabase : IDisposable
{
    private readonly SqliteConnection _connection;

    public TestDatabase()
    {
        _connection = new SqliteConnection("Data Source=:memory:");
        _connection.Open();

        using var context = CreateContext();
        context.Database.EnsureCreated();
        SeedData.InitializeAsync(context).GetAwaiter().GetResult();
    }

    public ApplicationDbContext CreateContext()
    {
        var options = new DbContextOptionsBuilder<ApplicationDbContext>()
            .UseSqlite(_connection)
            .Options;
        return new ApplicationDbContext(options);
    }

    public static ApplicationUser AddUser(ApplicationDbContext context, string name)
    {
        var user = new ApplicationUser
        {
            Id = $"user-{name}",
            UserName = $"{name}@example.com",
            NormalizedUserName = $"{name}@example.com".ToUpperInvariant(),
            Email = $"{name}@example.com",
            NormalizedEmail = $"{name}@example.com".ToUpperInvariant(),
            SecurityStamp = Guid.NewGuid().ToString(),
        };
        context.Users.Add(user);
        context.SaveChanges();
        return user;
    }

    public static Address AddAddress(ApplicationDbContext context, string userId, string street = "1 Main St")
    {
        var address = new Address { UserId = userId, Street = street, City = "Springfield", Country = "USA", ZipCode = "12345" };
        context.Addresses.Add(address);
        context.SaveChanges();
        return address;
    }

    public void Dispose() => _connection.Dispose();
}
