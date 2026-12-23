using Microsoft.AspNetCore.Identity;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Options;
using ShoppingApp.Data;
using ShoppingApp.Data.Worlds;

namespace ShoppingApp.Services
{
    /// <summary>Bound from the "Demo" configuration section.</summary>
    public class DemoOptions
    {
        public const string SectionName = "Demo";
        public const string RateLimitPolicy = "demo-start";

        /// <summary>Guest accounts (and all their data) are deleted this long after creation.</summary>
        public TimeSpan GuestLifetime { get; set; } = TimeSpan.FromHours(24);

        /// <summary>How many demo accounts one IP address may create per hour.</summary>
        public int StartsPerHourPerIp { get; set; } = 10;
    }

    /// <param name="OrderIds">Order id for each seeded support situation (see <see cref="DemoCustomerHistory"/>).</param>
    public record GuestAccount(ApplicationUser User, IReadOnlyDictionary<string, int> OrderIds);

    /// <summary>
    /// "Try the demo": each visitor gets a private, password-less account pre-filled with
    /// <see cref="DemoCustomerHistory"/>, so visitors never see or change each other's data.
    /// </summary>
    public interface IGuestAccountService
    {
        /// <summary>Deletes expired guests, then creates and seeds a new one. The caller signs it in.</summary>
        /// <param name="fixedId">Use this account id (and name) instead of a random one: for replayed evals.</param>
        Task<GuestAccount> CreateGuestAsync(string? fixedId = null);

        /// <summary>Deletes guest accounts older than the configured lifetime, with all their data. Returns how many.</summary>
        Task<int> DeleteExpiredGuestsAsync();
    }

    public class GuestAccountService : IGuestAccountService
    {
        private readonly ApplicationDbContext _context;
        private readonly UserManager<ApplicationUser> _userManager;
        private readonly TimeProvider _clock;
        private readonly DemoOptions _options;
        private readonly ILogger<GuestAccountService> _logger;

        public GuestAccountService(ApplicationDbContext context, UserManager<ApplicationUser> userManager, TimeProvider clock,
            IOptions<DemoOptions> options, ILogger<GuestAccountService> logger)
        {
            _context = context;
            _userManager = userManager;
            _clock = clock;
            _options = options.Value;
            _logger = logger;
        }

        public async Task<GuestAccount> CreateGuestAsync(string? fixedId = null)
        {
            await DeleteExpiredGuestsAsync();

            var now = _clock.GetUtcNow().UtcDateTime;
            var name = fixedId ?? $"guest-{Guid.NewGuid():N}"[..14];
            var user = new ApplicationUser
            {
                UserName = $"{name}@demo.invalid",
                Email = $"{name}@demo.invalid",
                EmailConfirmed = true,
                IsGuest = true,
                CreatedAt = now,
            };
            if (fixedId != null)
            {
                user.Id = fixedId;
            }

            var created = await _userManager.CreateAsync(user);
            if (!created.Succeeded)
            {
                throw new InvalidOperationException("Could not create guest account: " +
                    string.Join("; ", created.Errors.Select(e => e.Description)));
            }

            var orders = await DemoCustomerHistory.SeedAsync(_context, user.Id, now);
            await _context.SaveChangesAsync();
            return new GuestAccount(user, orders.ToDictionary(kv => kv.Key, kv => kv.Value.Id));
        }

        public async Task<int> DeleteExpiredGuestsAsync()
        {
            var cutoff = _clock.GetUtcNow().UtcDateTime - _options.GuestLifetime;
            var expired = _context.Users.Where(u => u.IsGuest && u.CreatedAt < cutoff).Select(u => u.Id);
            if (!await expired.AnyAsync())
            {
                return 0;
            }

            // Foreign keys do not cascade in the database (see ApplicationDbContext), so delete
            // children before parents, all in one transaction run through the execution strategy.
            var strategy = _context.Database.CreateExecutionStrategy();
            var deleted = await strategy.ExecuteAsync(async () =>
            {
                await using var transaction = await _context.Database.BeginTransactionAsync();

                await _context.ShipmentEvents.Where(e => expired.Contains(e.Shipment!.Order!.UserId)).ExecuteDeleteAsync();
                await _context.ShipmentItems.Where(i => expired.Contains(i.Shipment!.Order!.UserId)).ExecuteDeleteAsync();
                await _context.Shipments.Where(s => expired.Contains(s.Order!.UserId)).ExecuteDeleteAsync();
                await _context.Refunds.Where(r => expired.Contains(r.Order!.UserId)).ExecuteDeleteAsync();
                await _context.ReturnItems.Where(i => expired.Contains(i.ReturnRequest!.UserId)).ExecuteDeleteAsync();
                await _context.ReturnRequests.Where(r => expired.Contains(r.UserId)).ExecuteDeleteAsync();
                await _context.SupportTickets.Where(t => expired.Contains(t.UserId)).ExecuteDeleteAsync();
                await _context.OrderStatusEvents.Where(e => expired.Contains(e.Order!.UserId)).ExecuteDeleteAsync();
                await _context.OrderItems.Where(i => expired.Contains(i.Order.UserId)).ExecuteDeleteAsync();
                await _context.Orders.Where(o => expired.Contains(o.UserId)).ExecuteDeleteAsync();
                await _context.ShoppingCartItems.Where(i => expired.Contains(i.ShoppingCart.UserId)).ExecuteDeleteAsync();
                await _context.ShoppingCarts.Where(c => expired.Contains(c.UserId)).ExecuteDeleteAsync();
                await _context.Addresses.Where(a => expired.Contains(a.UserId)).ExecuteDeleteAsync();
                await _context.UserClaims.Where(c => expired.Contains(c.UserId)).ExecuteDeleteAsync();
                await _context.UserLogins.Where(l => expired.Contains(l.UserId)).ExecuteDeleteAsync();
                await _context.UserTokens.Where(t => expired.Contains(t.UserId)).ExecuteDeleteAsync();
                await _context.UserRoles.Where(r => expired.Contains(r.UserId)).ExecuteDeleteAsync();
                var users = await _context.Users.Where(u => u.IsGuest && u.CreatedAt < cutoff).ExecuteDeleteAsync();

                await transaction.CommitAsync();
                return users;
            });

            _logger.LogInformation("Deleted {Count} expired guest accounts", deleted);
            return deleted;
        }
    }
}
