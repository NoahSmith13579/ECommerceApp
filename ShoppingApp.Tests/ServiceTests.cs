using Microsoft.EntityFrameworkCore;
using ShoppingApp.Models;
using ShoppingApp.Services;

namespace ShoppingApp.Tests;

public class ShoppingCartServiceTests : IDisposable
{
    private readonly TestDatabase _db = new();

    public void Dispose() => _db.Dispose();

    [Fact]
    public async Task AddItem_twice_increments_quantity_and_totals()
    {
        using var context = _db.CreateContext();
        var alice = TestDatabase.AddUser(context, "alice");
        var service = new ShoppingCartService(context);
        var product = await context.Products.FirstAsync();

        Assert.True(await service.AddItem(alice.Id, product.Id));
        Assert.True(await service.AddItem(alice.Id, product.Id));

        var cart = await service.GetShoppingCartAsync(alice.Id);
        Assert.Single(cart.CartItems);
        Assert.Equal(2, service.CountItemsInCart(cart));
        Assert.Equal(product.Price * 2, service.TotalPriceOfCart(cart));
    }

    [Fact]
    public async Task AddItem_unknown_product_returns_false()
    {
        using var context = _db.CreateContext();
        var alice = TestDatabase.AddUser(context, "alice");
        var service = new ShoppingCartService(context);

        Assert.False(await service.AddItem(alice.Id, productId: 99999));
        Assert.Empty((await service.GetShoppingCartAsync(alice.Id)).CartItems);
    }

    [Fact]
    public async Task Cannot_change_or_remove_another_users_cart_item()
    {
        string bobItemId;
        string aliceId;
        using (var setup = _db.CreateContext())
        {
            aliceId = TestDatabase.AddUser(setup, "alice").Id;
            var bob = TestDatabase.AddUser(setup, "bob");
            var setupService = new ShoppingCartService(setup);
            await setupService.AddItem(bob.Id, (await setup.Products.FirstAsync()).Id);
            bobItemId = (await setupService.GetShoppingCartAsync(bob.Id)).CartItems.Single().CartItemId;
        }

        using var context = _db.CreateContext();
        var service = new ShoppingCartService(context);

        Assert.False(await service.ChangeItemQuantityAsync(aliceId, bobItemId, +5));
        Assert.False(await service.RemoveCartItemAsync(aliceId, bobItemId));

        using var verify = _db.CreateContext();
        var bobItem = await verify.ShoppingCartItems.SingleAsync(i => i.CartItemId == bobItemId);
        Assert.Equal(1, bobItem.Quantity);
    }

    [Fact]
    public async Task Decreasing_to_zero_removes_the_line()
    {
        using var context = _db.CreateContext();
        var alice = TestDatabase.AddUser(context, "alice");
        var service = new ShoppingCartService(context);
        await service.AddItem(alice.Id, (await context.Products.FirstAsync()).Id);
        var itemId = (await service.GetShoppingCartAsync(alice.Id)).CartItems.Single().CartItemId;

        Assert.True(await service.ChangeItemQuantityAsync(alice.Id, itemId, -1));

        using var verify = _db.CreateContext();
        Assert.False(await verify.ShoppingCartItems.AnyAsync(i => i.CartItemId == itemId));
    }
}

public class OrderServiceTests : IDisposable
{
    private readonly TestDatabase _db = new();

    public void Dispose() => _db.Dispose();

    private static OrderService CreateService(Data.ApplicationDbContext context) =>
        new(context, new ShoppingCartService(context));

    [Fact]
    public async Task PlaceOrder_creates_order_from_cart_and_empties_it()
    {
        using var context = _db.CreateContext();
        var alice = TestDatabase.AddUser(context, "alice");
        var address = TestDatabase.AddAddress(context, alice.Id);
        var cartService = new ShoppingCartService(context);
        var products = await context.Products.OrderBy(p => p.Id).Take(2).ToListAsync();
        await cartService.AddItem(alice.Id, products[0].Id);
        await cartService.AddItem(alice.Id, products[0].Id);
        await cartService.AddItem(alice.Id, products[1].Id);

        var result = await new OrderService(context, cartService).PlaceOrderAsync(alice.Id, address.Id);

        Assert.True(result.Succeeded);
        using var verify = _db.CreateContext();
        var order = await verify.Orders.Include(o => o.OrderItems).SingleAsync();
        Assert.Equal(alice.Id, order.UserId);
        Assert.Equal(address.Id, order.AddressId);
        Assert.Equal(products[0].Price * 2 + products[1].Price, order.TotalPrice);
        Assert.Equal(2, order.OrderItems.Count);
        Assert.Empty(await verify.ShoppingCartItems.ToListAsync());
    }

    [Fact]
    public async Task PlaceOrder_with_empty_cart_fails()
    {
        using var context = _db.CreateContext();
        var alice = TestDatabase.AddUser(context, "alice");
        var address = TestDatabase.AddAddress(context, alice.Id);

        var result = await CreateService(context).PlaceOrderAsync(alice.Id, address.Id);

        Assert.Equal(PlaceOrderError.EmptyCart, result.Error);
        Assert.Empty(await context.Orders.ToListAsync());
    }

    [Fact]
    public async Task PlaceOrder_to_another_users_address_fails_and_keeps_cart()
    {
        using var context = _db.CreateContext();
        var alice = TestDatabase.AddUser(context, "alice");
        var bob = TestDatabase.AddUser(context, "bob");
        var bobsAddress = TestDatabase.AddAddress(context, bob.Id);
        var cartService = new ShoppingCartService(context);
        await cartService.AddItem(alice.Id, (await context.Products.FirstAsync()).Id);

        var result = await new OrderService(context, cartService).PlaceOrderAsync(alice.Id, bobsAddress.Id);

        Assert.Equal(PlaceOrderError.InvalidAddress, result.Error);
        Assert.Empty(await context.Orders.ToListAsync());
        Assert.Single((await cartService.GetShoppingCartAsync(alice.Id)).CartItems);
    }

    [Fact]
    public async Task GetOrder_returns_null_for_missing_or_foreign_orders()
    {
        using var context = _db.CreateContext();
        var alice = TestDatabase.AddUser(context, "alice");
        var bob = TestDatabase.AddUser(context, "bob");
        var bobsAddress = TestDatabase.AddAddress(context, bob.Id);
        var cartService = new ShoppingCartService(context);
        await cartService.AddItem(bob.Id, (await context.Products.FirstAsync()).Id);
        var bobsOrder = (await new OrderService(context, cartService).PlaceOrderAsync(bob.Id, bobsAddress.Id)).Order!;

        var service = CreateService(context);

        Assert.Null(await service.GetOrderAsync(alice.Id, bobsOrder.Id));
        Assert.Null(await service.GetOrderAsync(alice.Id, orderId: 99999));
        Assert.NotNull(await service.GetOrderAsync(bob.Id, bobsOrder.Id));
    }

    [Fact]
    public async Task GetOrders_only_lists_own_orders_newest_first()
    {
        using var context = _db.CreateContext();
        var alice = TestDatabase.AddUser(context, "alice");
        var bob = TestDatabase.AddUser(context, "bob");
        var aliceAddress = TestDatabase.AddAddress(context, alice.Id);
        var bobAddress = TestDatabase.AddAddress(context, bob.Id);
        context.Orders.AddRange(
            new Order { UserId = alice.Id, AddressId = aliceAddress.Id, OrderDate = new DateTime(2026, 1, 1), TotalPrice = 1 },
            new Order { UserId = alice.Id, AddressId = aliceAddress.Id, OrderDate = new DateTime(2026, 2, 1), TotalPrice = 2 },
            new Order { UserId = bob.Id, AddressId = bobAddress.Id, OrderDate = new DateTime(2026, 3, 1), TotalPrice = 3 });
        await context.SaveChangesAsync();

        var orders = await CreateService(context).GetOrdersAsync(alice.Id, page: 1, pageSize: 5);

        Assert.Equal(new[] { 2m, 1m }, orders.Select(o => o.TotalPrice));
        Assert.Equal(2, orders.TotalCount);
    }
}

public class AddressServiceTests : IDisposable
{
    private readonly TestDatabase _db = new();

    public void Dispose() => _db.Dispose();

    [Fact]
    public async Task Create_assigns_the_caller_as_owner()
    {
        using var context = _db.CreateContext();
        var alice = TestDatabase.AddUser(context, "alice");
        var bob = TestDatabase.AddUser(context, "bob");

        var created = await new AddressService(context).CreateAddressAsync(alice.Id,
            new Address { UserId = bob.Id, Street = "2 Elm St", City = "Shelbyville", Country = "USA", ZipCode = "54321" });

        Assert.Equal(alice.Id, created.UserId);
    }

    [Fact]
    public async Task Cannot_read_or_update_another_users_address()
    {
        using var context = _db.CreateContext();
        var alice = TestDatabase.AddUser(context, "alice");
        var bob = TestDatabase.AddUser(context, "bob");
        var bobsAddress = TestDatabase.AddAddress(context, bob.Id, street: "1 Bob St");
        var service = new AddressService(context);

        Assert.Null(await service.GetAddressAsync(alice.Id, bobsAddress.Id));
        Assert.False(await service.UpdateAddressAsync(alice.Id,
            new Address { Id = bobsAddress.Id, Street = "Hijacked", City = "X", Country = "Y", ZipCode = "1" }));

        using var verify = _db.CreateContext();
        var unchanged = await verify.Addresses.SingleAsync(a => a.Id == bobsAddress.Id);
        Assert.Equal("1 Bob St", unchanged.Street);
        Assert.Equal(bob.Id, unchanged.UserId);
    }
}
