using Microsoft.AspNetCore.Identity;
using System.Text.Json.Serialization;
using System.Threading.RateLimiting;
using Microsoft.Data.SqlClient;
using ShoppingApp.Api;
using ShoppingApp.Data;
using ShoppingApp.Services;

var builder = WebApplication.CreateBuilder(args);
var configuration = builder.Configuration;

builder.Services.AddApplicationDatabase(configuration);
builder.Services.AddDatabaseDeveloperPageExceptionFilter();

builder.Services.AddDefaultIdentity<ApplicationUser>(options => options.SignIn.RequireConfirmedAccount = false)
    .AddRoles<IdentityRole>()
    .AddEntityFrameworkStores<ApplicationDbContext>();

// Enums travel as their names in JSON (the agent API), as they are stored in the database.
builder.Services.AddControllersWithViews()
    .AddJsonOptions(options => options.JsonSerializerOptions.Converters.Add(new JsonStringEnumConverter()));

// Google sign-in is optional so the app can run locally, in tests and in evals without OAuth secrets.
var googleClientId = configuration["Authentication:Google:ClientId"];
var googleClientSecret = configuration["Authentication:Google:ClientSecret"];
if (!string.IsNullOrEmpty(googleClientId) && !string.IsNullOrEmpty(googleClientSecret))
{
    builder.Services.AddAuthentication()
        .AddGoogle(googleOptions =>
        {
            googleOptions.ClientId = googleClientId;
            googleOptions.ClientSecret = googleClientSecret;
        });
}

builder.Services.AddSingleton(EvalOptions.Clock(configuration, builder.Environment));
builder.Services.Configure<ShopPolicy>(configuration.GetSection(ShopPolicy.SectionName));
builder.Services.Configure<FulfillmentSimulationOptions>(configuration.GetSection(FulfillmentSimulationOptions.SectionName));
builder.Services.Configure<DemoOptions>(configuration.GetSection(DemoOptions.SectionName));
// The support chat widget: shown only when SupportChat:AgentUrl points at a deployed agent service.
builder.Services.Configure<SupportChatOptions>(configuration.GetSection(SupportChatOptions.SectionName));

builder.Services.AddScoped<IShoppingCartService, ShoppingCartService>();
builder.Services.AddScoped<IOrderService, OrderService>();
builder.Services.AddScoped<IAddressService, AddressService>();
builder.Services.AddScoped<ICatalogService, CatalogService>();
builder.Services.AddScoped<IFulfillmentSimulator, FulfillmentSimulator>();
builder.Services.AddScoped<IReturnService, ReturnService>();
builder.Services.AddScoped<IRefundService, RefundService>();
builder.Services.AddScoped<ISupportTicketService, SupportTicketService>();
builder.Services.AddScoped<IGuestAccountService, GuestAccountService>();
builder.Services.AddSingleton<IPolicyDocumentProvider>(sp => new PolicyDocumentProvider(sp.GetRequiredService<IWebHostEnvironment>()));

// /api/agent/*: the support agent's tools, called with a short-lived per-user token. /api/eval/*: evals only.
builder.Services.AddAgentApi(configuration);

// "Try the demo" creates an account per click; cap it per client IP.
builder.Services.AddRateLimiter(options =>
{
    options.RejectionStatusCode = StatusCodes.Status429TooManyRequests;
    options.AddPolicy(DemoOptions.RateLimitPolicy, context =>
        RateLimitPartition.GetFixedWindowLimiter(
            context.Connection.RemoteIpAddress?.ToString() ?? "unknown",
            _ => new FixedWindowRateLimiterOptions
            {
                PermitLimit = configuration.GetValue(DemoOptions.SectionName + ":StartsPerHourPerIp", 10),
                Window = TimeSpan.FromHours(1),
            }));
});

var app = builder.Build();

if (app.Services.GetRequiredService<AgentSigningKey>().IsEphemeral)
{
    app.Logger.LogWarning("AgentApi:SigningKey is not set; agent tokens are signed with a key generated at startup.");
}

// Graceful fallback while a serverless Azure SQL database resumes from auto-pause.
app.Use(async (context, next) =>
{
    try
    {
        await next.Invoke();
    }
    catch (SqlException ex)
    {
        var logger = context.RequestServices.GetRequiredService<ILogger<Program>>();
        logger.LogWarning(ex, "Database warming up after idle...");

        context.Response.StatusCode = StatusCodes.Status503ServiceUnavailable;
        context.Response.Headers.RetryAfter = "10";
        if (context.Request.Path.StartsWithSegments("/api"))
        {
            // The agent's client retries 503s with backoff.
            await context.Response.WriteAsJsonAsync(new AgentError("DatabaseWakingUp", "The database is resuming; retry shortly."));
            return;
        }
        await context.Response.WriteAsync(@"
            <html><head><meta http-equiv='refresh' content='10'></head>
            <body style='font-family:sans-serif;text-align:center;margin-top:20vh;'>
                <h2> Waking up the database...</h2>
                <p>Please wait a few seconds and refresh the page.</p>
            </body></html>");
    }
});

if (app.Environment.IsDevelopment())
{
    app.UseMigrationsEndPoint();
}
else
{
    app.UseExceptionHandler("/Home/Error");
    app.UseHsts();
}

await DatabaseInitializer.InitializeAsync(app.Services);

app.UseHttpsRedirection();
app.UseStaticFiles();
app.UseRouting();
app.UseAuthentication();
app.UseAuthorization();
app.UseRateLimiter();

app.MapControllerRoute(
    name: "default",
    pattern: "{controller=Home}/{action=Index}/{id?}");
app.MapRazorPages();

app.Run();

// Exposed for WebApplicationFactory in integration tests.
public partial class Program { }
