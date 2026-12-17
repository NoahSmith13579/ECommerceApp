using System.Security.Cryptography;
using System.Text;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Microsoft.Extensions.Options;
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
        private readonly IGuestAccountService _guests;
        private readonly IAgentTokenService _tokens;
        private readonly EvalOptions _options;
        private readonly IWebHostEnvironment _environment;

        public EvalController(IGuestAccountService guests, IAgentTokenService tokens, IOptions<EvalOptions> options,
            IWebHostEnvironment environment)
        {
            _guests = guests;
            _tokens = tokens;
            _options = options.Value;
            _environment = environment;
        }

        [HttpPost("reset")]
        public async Task<IActionResult> Reset()
        {
            if (!_options.Enabled || _environment.IsProduction() || string.IsNullOrEmpty(_options.ApiKey))
            {
                return NotFound();
            }
            if (!KeyMatches(Request.Headers[EvalOptions.KeyHeader].ToString(), _options.ApiKey))
            {
                return Unauthorized(new AgentError("InvalidEvalKey", $"Send the configured key in {EvalOptions.KeyHeader}."));
            }

            var guest = await _guests.CreateGuestAsync();
            var token = _tokens.Issue(guest.User.Id);
            return Ok(new EvalWorldResponse(guest.User.Id, guest.User.Email!, token.Token, token.ExpiresAt, guest.User.CreatedAt, guest.OrderIds));
        }

        private static bool KeyMatches(string sent, string expected) =>
            CryptographicOperations.FixedTimeEquals(
                SHA256.HashData(Encoding.UTF8.GetBytes(sent)),
                SHA256.HashData(Encoding.UTF8.GetBytes(expected)));
    }
}
