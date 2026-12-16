using System.Net;
using Microsoft.EntityFrameworkCore;
using ShoppingApp.Models;
using ShoppingApp.Services;

namespace ShoppingApp.Tests;

/// <summary>
/// End-to-end checks that one signed-in user cannot read or change another user's data,
/// and that missing records do not crash the app.
/// </summary>
public class AuthorizationTests : IClassFixture<ShoppingAppFactory>
{
    private readonly ShoppingAppFactory _factory;

    public AuthorizationTests(ShoppingAppFactory factory)
    {
        _factory = factory;
    }

    /// <summary>Creates two fresh users; the second has an address, a cart line and a placed order.</summary>
    private async Task<(string Attacker, string Victim, int VictimAddressId, string VictimCartItemId, int VictimOrderId)> ArrangeTwoUsersAsync()
    {
        var attacker = $"a{Guid.NewGuid():N}";
        var victim = $"v{Guid.NewGuid():N}";

        return await _factory.WithDbAsync(async context =>
        {
            TestDatabase.AddUser(context, attacker);
            var victimUser = TestDatabase.AddUser(context, victim);
            var address = TestDatabase.AddAddress(context, victimUser.Id, street: "1 Victim St");

            var cart = new ShoppingCartService(context);
            var products = await context.Products.OrderBy(p => p.Id).Take(2).ToListAsync();
            await cart.AddItem(victimUser.Id, products[0].Id);
            var order = (await new TestServices().Orders(context).PlaceOrderAsync(victimUser.Id, address.Id)).Order!;

            await cart.AddItem(victimUser.Id, products[1].Id);
            var cartItemId = (await cart.GetShoppingCartAsync(victimUser.Id)).CartItems.Single().CartItemId;

            return (attacker, victim, address.Id, cartItemId, order.Id);
        });
    }

    [Fact]
    public async Task App_starts_on_sqlite_and_seeds_catalog()
    {
        var count = await _factory.WithDbAsync(context => context.Products.CountAsync());
        Assert.Equal(14, count);
    }

    [Fact]
    public async Task Anonymous_users_are_challenged_on_protected_pages()
    {
        var client = _factory.CreateClientFor(userName: null);

        var response = await client.GetAsync("/OrderArchiveViewModel/Index");

        Assert.Equal(HttpStatusCode.Unauthorized, response.StatusCode);
    }

    [Fact]
    public async Task Order_details_for_missing_order_redirects_instead_of_crashing()
    {
        var (attacker, _, _, _, _) = await ArrangeTwoUsersAsync();
        var client = _factory.CreateClientFor(attacker);

        var response = await client.GetAsync("/OrderArchiveViewModel/Details?orderId=999999");

        Assert.Equal(HttpStatusCode.Redirect, response.StatusCode);
    }

    [Fact]
    public async Task Order_details_of_another_user_are_not_shown()
    {
        var (attacker, victim, _, _, victimOrderId) = await ArrangeTwoUsersAsync();

        var asAttacker = await _factory.CreateClientFor(attacker).GetAsync($"/OrderArchiveViewModel/Details?orderId={victimOrderId}");
        var asVictim = await _factory.CreateClientFor(victim).GetAsync($"/OrderArchiveViewModel/Details?orderId={victimOrderId}");

        Assert.Equal(HttpStatusCode.Redirect, asAttacker.StatusCode);
        Assert.Equal(HttpStatusCode.OK, asVictim.StatusCode);
    }

    [Theory]
    [InlineData("IncreaseItem")]
    [InlineData("DecreaseItem")]
    [InlineData("RemoveItem")]
    public async Task Cannot_modify_another_users_cart_item(string action)
    {
        var (attacker, _, _, victimCartItemId, _) = await ArrangeTwoUsersAsync();
        var client = _factory.CreateClientFor(attacker);

        var response = await ShoppingAppFactory.PostFormAsync(client, $"/OrderViewModel/{action}",
            new() { ["cartItemId"] = victimCartItemId });
        Assert.Equal(HttpStatusCode.Redirect, response.StatusCode);

        var item = await _factory.WithDbAsync(context =>
            context.ShoppingCartItems.AsNoTracking().SingleOrDefaultAsync(i => i.CartItemId == victimCartItemId));
        Assert.NotNull(item);
        Assert.Equal(1, item!.Quantity);
    }

    [Fact]
    public async Task Cannot_view_another_users_address_edit_form()
    {
        var (attacker, _, victimAddressId, _, _) = await ArrangeTwoUsersAsync();

        var response = await _factory.CreateClientFor(attacker).GetAsync($"/Address/Edit?addressId={victimAddressId}");

        Assert.Equal(HttpStatusCode.NotFound, response.StatusCode);
    }

    [Fact]
    public async Task Cannot_overwrite_another_users_address()
    {
        var (attacker, _, victimAddressId, _, _) = await ArrangeTwoUsersAsync();
        var client = _factory.CreateClientFor(attacker);
        var token = await ShoppingAppFactory.GetAntiforgeryTokenAsync(client, "/Address/Create");

        var response = await client.PostAsync("/Address/Edit", new FormUrlEncodedContent(new Dictionary<string, string>
        {
            ["__RequestVerificationToken"] = token,
            ["Id"] = victimAddressId.ToString(),
            ["Street"] = "Hijacked",
            ["City"] = "Nowhere",
            ["Country"] = "Nowhere",
            ["ZipCode"] = "00000",
            ["UserId"] = $"user-{attacker}",
        }));

        Assert.Equal(HttpStatusCode.NotFound, response.StatusCode);
        var address = await _factory.WithDbAsync(context =>
            context.Addresses.AsNoTracking().SingleAsync(a => a.Id == victimAddressId));
        Assert.Equal("1 Victim St", address.Street);
        Assert.NotEqual($"user-{attacker}", address.UserId);
    }

    [Fact]
    public async Task Cannot_check_out_to_another_users_address()
    {
        var (attacker, _, victimAddressId, _, _) = await ArrangeTwoUsersAsync();
        var client = _factory.CreateClientFor(attacker);
        await ShoppingAppFactory.PostFormAsync(client, "/ProductViewModel/AddItemToCart", new() { ["productId"] = "1" });
        var token = await ShoppingAppFactory.GetAntiforgeryTokenAsync(client, "/Address/Create");

        var response = await client.PostAsync("/OrderViewModel/Checkout", new FormUrlEncodedContent(new Dictionary<string, string>
        {
            ["__RequestVerificationToken"] = token,
            ["AddressId"] = victimAddressId.ToString(),
            ["TotalPrice"] = "0",
        }));

        Assert.Equal(HttpStatusCode.Redirect, response.StatusCode);
        var attackerOrders = await _factory.WithDbAsync(context =>
            context.Orders.CountAsync(o => o.UserId == $"user-{attacker}"));
        Assert.Equal(0, attackerOrders);
    }

    [Fact]
    public async Task Created_address_belongs_to_signed_in_user_even_if_form_says_otherwise()
    {
        var (attacker, victim, _, _, _) = await ArrangeTwoUsersAsync();
        var client = _factory.CreateClientFor(attacker);
        var token = await ShoppingAppFactory.GetAntiforgeryTokenAsync(client, "/Address/Create");

        await client.PostAsync("/Address/Create", new FormUrlEncodedContent(new Dictionary<string, string>
        {
            ["__RequestVerificationToken"] = token,
            ["Street"] = "9 Planted St",
            ["City"] = "Springfield",
            ["Country"] = "USA",
            ["ZipCode"] = "12345",
            ["UserId"] = $"user-{victim}",
        }));

        var planted = await _factory.WithDbAsync(context =>
            context.Addresses.AsNoTracking().SingleAsync(a => a.Street == "9 Planted St"));
        Assert.Equal($"user-{attacker}", planted.UserId);
    }
}
