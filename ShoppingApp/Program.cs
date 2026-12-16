using Microsoft.AspNetCore.Identity;
using Microsoft.Data.SqlClient;
using ShoppingApp.Data;
using ShoppingApp.Services;

var builder = WebApplication.CreateBuilder(args);
var configuration = builder.Configuration;

builder.Services.AddApplicationDatabase(configuration);
builder.Services.AddDatabaseDeveloperPageExceptionFilter();

builder.Services.AddDefaultIdentity<ApplicationUser>(options => options.SignIn.RequireConfirmedAccount = false)
    .AddRoles<IdentityRole>()
    .AddEntityFrameworkStores<ApplicationDbContext>();

builder.Services.AddControllersWithViews();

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

builder.Services.AddScoped<IShoppingCartService, ShoppingCartService>();
builder.Services.AddScoped<IOrderService, OrderService>();
builder.Services.AddScoped<IAddressService, AddressService>();
builder.Services.AddScoped<ICatalogService, CatalogService>();

var app = builder.Build();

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

app.MapControllerRoute(
    name: "default",
    pattern: "{controller=Home}/{action=Index}/{id?}");
app.MapRazorPages();

app.Run();

// Exposed for WebApplicationFactory in integration tests.
public partial class Program { }
