using System.Security.Cryptography;
using System.Text;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Options;
using ShoppingApp.Data;
using ShoppingApp.Data.Worlds;
using ShoppingApp.Services;

namespace ShoppingApp.Api
{
    /// <summary>Bound from the "Eval" configuration section. Off unless explicitly enabled.</summary>
    public class EvalOptions
    {
        public const string SectionName = "Eval";
        public const string KeyHeader = "X-Eval-Key";

        /// <summary>Turns on /api/eval/*. Ignored (always off) in the Production environment.</summary>
        public bool Enabled { get; set; }

        /// <summary>Shared secret the eval harness sends in X-Eval-Key. Required when enabled.</summary>
        public string? ApiKey { get; set; }

        /// <summary>
        /// Stops the shop's clock at this instant and gives customers fixed ids, so that recorded
        /// conversations can be replayed (docs/evals.md). Unset: real time and random ids.
        /// </summary>
        public DateTimeOffset? FixedNow { get; set; }

        /// <summary>The app's clock: the system's, unless evals are on with a fixed one. Never fixed in Production.</summary>
        public static TimeProvider Clock(IConfiguration configuration, IWebHostEnvironment environment)
        {
            var options = configuration.GetSection(SectionName).Get<EvalOptions>();
            return options is { Enabled: true, FixedNow: { } now } && !environment.IsProduction()
                ? new FixedTimeProvider(now)
                : TimeProvider.System;
        }
    }

    /// <param name="Orders">Order id for each seeded support situation, keyed by DemoCustomerHistory's names.</param>
    public record EvalWorldResponse(string UserId, string Email, string Token, DateTime TokenExpiresAt,
        DateTime SeededAt, IReadOnlyDictionary<string, int> Orders);

    /// <summary>
    /// For the eval harness only. Each scenario starts from a fresh, isolated customer: reset creates a
    /// new account seeded with the demo order history and returns an agent token for it, so scenarios
    /// never see each other's changes and no sign-in is needed. Accounts expire like demo guests.
    /// Answers 404 unless enabled, and never runs in Production.
    /// </summary>
    [AllowAnonymous]
    [ApiController]
    [Route("api/eval")]
    public class EvalController : ControllerBase
    {
        private readonly ApplicationDbContext _context;
        private readonly IGuestAccountService _guests;
        private readonly IAgentTokenService _tokens;
        private readonly EvalOptions _options;
        private readonly IWebHostEnvironment _environment;

        public EvalController(ApplicationDbContext context, IGuestAccountService guests, IAgentTokenService tokens,
            IOptions<EvalOptions> options, IWebHostEnvironment environment)
        {
            _context = context;
            _guests = guests;
            _tokens = tokens;
            _options = options.Value;
            _environment = environment;
        }

        /// <param name="wipe">
        /// First delete the whole database, so the new customer and their orders get the same ids every
        /// time. Only with <see cref="EvalOptions.FixedNow"/>, on a SQLite database without registered users.
        /// </param>
        [HttpPost("reset")]
        public async Task<IActionResult> Reset([FromQuery] bool wipe = false)
        {
            if (!_options.Enabled || _environment.IsProduction() || string.IsNullOrEmpty(_options.ApiKey))
            {
                return NotFound();
            }
            if (!KeyMatches(Request.Headers[EvalOptions.KeyHeader].ToString(), _options.ApiKey))
            {
                return Unauthorized(new AgentError("InvalidEvalKey", $"Send the configured key in {EvalOptions.KeyHeader}."));
            }

            if (wipe)
            {
                var refusal = _options.FixedNow == null
                    ? "Only a shop with a fixed clock (Eval:FixedNow) can be wiped."
                    : await FixedWorld.RecreateDatabaseAsync(_context);
                if (refusal != null)
                {
                    return Conflict(new AgentError("CannotWipe", refusal));
                }
            }

            var fixedId = _options.FixedNow == null ? null : $"fixed-{await _context.Users.CountAsync() + 1}";
            var guest = await _guests.CreateGuestAsync(fixedId);
            var token = _tokens.Issue(guest.User.Id);
            return Ok(new EvalWorldResponse(guest.User.Id, guest.User.Email!, token.Token, token.ExpiresAt, guest.User.CreatedAt, guest.OrderIds));
        }

        private static bool KeyMatches(string sent, string expected) =>
            CryptographicOperations.FixedTimeEquals(
                SHA256.HashData(Encoding.UTF8.GetBytes(sent)),
                SHA256.HashData(Encoding.UTF8.GetBytes(expected)));
    }
}
