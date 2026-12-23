using System.Security.Claims;
using System.Text.Encodings.Web;
using System.Text.RegularExpressions;
using Microsoft.AspNetCore.Authentication;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Mvc.Testing;
using Microsoft.AspNetCore.TestHost;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Options;
using ShoppingApp.Data;
using ShoppingApp.Data.Worlds;
using ShoppingApp.Services;

namespace ShoppingApp.Tests;

/// <summary>
/// Runs the real app against a throwaway SQLite file. Requests are signed in as the user named
/// in the X-Test-User header (see <see cref="TestAuthHandler"/>).
/// </summary>
public class ShoppingAppFactory : WebApplicationFactory<Program>
{
    public const int DemoStartsPerHour = 3;

    private readonly string _databasePath = Path.Combine(Path.GetTempPath(), $"shoppingapp-test-{Guid.NewGuid():N}.db");

    protected override void ConfigureWebHost(IWebHostBuilder builder)
    {
        builder.UseEnvironment("Testing");
        builder.UseSetting("Database:Provider", "Sqlite");
        builder.UseSetting("ConnectionStrings:DefaultConnection", $"Data Source={_databasePath};Pooling=False");
        builder.UseSetting("FulfillmentSimulation:Enabled", "false");
        builder.UseSetting("Demo:StartsPerHourPerIp", DemoStartsPerHour.ToString());

        builder.ConfigureTestServices(services =>
        {
            services.AddAuthentication()
                .AddScheme<AuthenticationSchemeOptions, TestAuthHandler>(TestAuthHandler.SchemeName, _ => { });
            services.PostConfigure<AuthenticationOptions>(options =>
            {
                options.DefaultScheme = TestAuthHandler.SchemeName;
                options.DefaultAuthenticateScheme = TestAuthHandler.SchemeName;
                options.DefaultChallengeScheme = TestAuthHandler.SchemeName;
            });
        });
    }

    public HttpClient CreateClientFor(string? userName)
    {
        var client = CreateClient(new WebApplicationFactoryClientOptions { AllowAutoRedirect = false });
        if (userName != null)
        {
            client.DefaultRequestHeaders.Add(TestAuthHandler.UserHeader, userName);
        }
        return client;
    }

    /// <summary>A client that calls /api/agent/* with an agent token for userId (and no test sign-in).</summary>
    public HttpClient CreateAgentClient(string userId) => CreateAgentClientWithToken(IssueAgentToken(userId));

    public HttpClient CreateAgentClientWithToken(string token)
    {
        var client = CreateClient(new WebApplicationFactoryClientOptions { AllowAutoRedirect = false });
        client.DefaultRequestHeaders.Authorization = new System.Net.Http.Headers.AuthenticationHeaderValue("Bearer", token);
        return client;
    }

    public string IssueAgentToken(string userId) => Services.GetRequiredService<IAgentTokenService>().Issue(userId).Token;

    /// <summary>A fresh user (name for X-Test-User, id for agent tokens) with the demo order history.</summary>
    public async Task<(string Name, string UserId, IReadOnlyDictionary<string, int> Orders)> CreateDemoUserAsync()
    {
        var name = $"d{Guid.NewGuid():N}";
        return await WithDbAsync(async context =>
        {
            var user = TestDatabase.AddUser(context, name);
            var orders = await DemoCustomerHistory.SeedAsync(context, user.Id, DateTime.UtcNow);
            await context.SaveChangesAsync();
            return (name, user.Id, (IReadOnlyDictionary<string, int>)orders.ToDictionary(kv => kv.Key, kv => kv.Value.Id));
        });
    }

    /// <summary>Runs a block against the app's database in its own scope.</summary>
    public async Task<T> WithDbAsync<T>(Func<ApplicationDbContext, Task<T>> action)
    {
        using var scope = Services.CreateScope();
        var context = scope.ServiceProvider.GetRequiredService<ApplicationDbContext>();
        return await action(context);
    }

    /// <summary>POSTs a form with the antiforgery token taken from tokenPage (any page with a form).</summary>
    public static async Task<HttpResponseMessage> PostFormAsync(HttpClient client, string url, Dictionary<string, string> fields,
        string tokenPage = "/Support/Create")
    {
        fields["__RequestVerificationToken"] = await GetAntiforgeryTokenAsync(client, tokenPage);
        return await client.PostAsync(url, new FormUrlEncodedContent(fields));
    }

    /// <summary>Fetches a form page and returns the antiforgery token in it.</summary>
    public static async Task<string> GetAntiforgeryTokenAsync(HttpClient client, string formUrl)
    {
        var html = await client.GetStringAsync(formUrl);
        var match = Regex.Match(html, "name=\"__RequestVerificationToken\" type=\"hidden\" value=\"([^\"]+)\"");
        Assert.True(match.Success, $"No antiforgery token found on {formUrl}");
        return match.Groups[1].Value;
    }

    protected override void Dispose(bool disposing)
    {
        base.Dispose(disposing);
        if (File.Exists(_databasePath))
        {
            File.Delete(_databasePath);
        }
    }
}

/// <summary>The app with /api/eval/* turned on (it is off by default, as in production).</summary>
public class EvalEnabledAppFactory : ShoppingAppFactory
{
    public const string EvalKey = "test-eval-key";

    protected override void ConfigureWebHost(IWebHostBuilder builder)
    {
        base.ConfigureWebHost(builder);
        builder.UseSetting("Eval:Enabled", "true");
        builder.UseSetting("Eval:ApiKey", EvalKey);
    }
}

/// <summary>The eval shop with a stopped clock and wipeable database, as recorded evals are replayed against.</summary>
public class FixedWorldAppFactory : EvalEnabledAppFactory
{
    protected override void ConfigureWebHost(IWebHostBuilder builder)
    {
        base.ConfigureWebHost(builder);
        builder.UseSetting("Eval:FixedNow", "2026-06-15T12:00:00Z");
    }
}

public class TestAuthHandler : AuthenticationHandler<AuthenticationSchemeOptions>
{
    public const string SchemeName = "Test";
    public const string UserHeader = "X-Test-User";

    public TestAuthHandler(IOptionsMonitor<AuthenticationSchemeOptions> options, ILoggerFactory logger, UrlEncoder encoder)
        : base(options, logger, encoder)
    {
    }

    protected override Task<AuthenticateResult> HandleAuthenticateAsync()
    {
        if (!Request.Headers.TryGetValue(UserHeader, out var name) || string.IsNullOrEmpty(name))
        {
            return Task.FromResult(AuthenticateResult.NoResult());
        }

        var identity = new ClaimsIdentity(new[]
        {
            new Claim(ClaimTypes.NameIdentifier, $"user-{name}"),
            new Claim(ClaimTypes.Name, $"{name}@example.com"),
        }, SchemeName);
        var ticket = new AuthenticationTicket(new ClaimsPrincipal(identity), SchemeName);
        return Task.FromResult(AuthenticateResult.Success(ticket));
    }
}
