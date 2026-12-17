using System.Security.Claims;
using System.Security.Cryptography;
using Microsoft.Extensions.Options;
using Microsoft.IdentityModel.JsonWebTokens;
using Microsoft.IdentityModel.Tokens;

namespace ShoppingApp.Services
{
    /// <summary>Bound from the "AgentApi" configuration section.</summary>
    public class AgentApiOptions
    {
        public const string SectionName = "AgentApi";
        public const string AuthenticationScheme = "AgentBearer";
        public const string AuthorizationPolicy = "Agent";
        public const string RateLimitPolicy = "agent-api";
        public const string Issuer = "ShoppingApp";
        public const string Audience = "ShoppingApp.Agent";
        public const string ScopeClaim = "scope";
        public const string ScopeValue = "agent";

        /// <summary>
        /// Base64 HMAC-SHA256 key (at least 32 bytes) that signs agent tokens. When it is not set, a random
        /// key is made at startup: tokens then stop working when the app restarts and are not shared between
        /// instances, which is fine for one instance, tests and evals.
        /// </summary>
        public string? SigningKey { get; set; }

        /// <summary>How long an agent token is valid. Short, because the agent acts as the user.</summary>
        public TimeSpan TokenLifetime { get; set; } = TimeSpan.FromMinutes(15);

        /// <summary>Agent API calls one user (token) may make per minute.</summary>
        public int RequestsPerMinute { get; set; } = 120;
    }

    /// <param name="Token">Send as "Authorization: Bearer {Token}" to /api/agent/*.</param>
    public record AgentToken(string Token, DateTime ExpiresAt);

    /// <summary>
    /// Issues the short-lived token the support agent uses to call /api/agent/* on behalf of one user.
    /// The token names the user; it carries no other permissions, so every call stays scoped to that user.
    /// </summary>
    public interface IAgentTokenService
    {
        AgentToken Issue(string userId);
    }

    public class AgentTokenService : IAgentTokenService
    {
        private readonly AgentSigningKey _key;
        private readonly TimeProvider _clock;
        private readonly AgentApiOptions _options;

        public AgentTokenService(AgentSigningKey key, TimeProvider clock, IOptions<AgentApiOptions> options)
        {
            _key = key;
            _clock = clock;
            _options = options.Value;
        }

        public AgentToken Issue(string userId)
        {
            var now = _clock.GetUtcNow().UtcDateTime;
            var expires = now + _options.TokenLifetime;
            var token = new JsonWebTokenHandler().CreateToken(new SecurityTokenDescriptor
            {
                Issuer = AgentApiOptions.Issuer,
                Audience = AgentApiOptions.Audience,
                IssuedAt = now,
                NotBefore = now,
                Expires = expires,
                Subject = new ClaimsIdentity(new[]
                {
                    new Claim(JwtRegisteredClaimNames.Sub, userId),
                    new Claim(JwtRegisteredClaimNames.Jti, Guid.NewGuid().ToString("N")),
                    new Claim(AgentApiOptions.ScopeClaim, AgentApiOptions.ScopeValue),
                }),
                SigningCredentials = new SigningCredentials(_key.Key, SecurityAlgorithms.HmacSha256),
            });
            return new AgentToken(token, expires);
        }
    }

    /// <summary>The key that signs and validates agent tokens (one per app instance).</summary>
    public sealed class AgentSigningKey
    {
        public SymmetricSecurityKey Key { get; }

        /// <summary>True when the key was generated at startup because none was configured.</summary>
        public bool IsEphemeral { get; }

        public AgentSigningKey(string? configuredBase64)
        {
            if (string.IsNullOrWhiteSpace(configuredBase64))
            {
                Key = new SymmetricSecurityKey(RandomNumberGenerator.GetBytes(32));
                IsEphemeral = true;
                return;
            }

            var bytes = Convert.FromBase64String(configuredBase64);
            if (bytes.Length < 32)
            {
                throw new InvalidOperationException($"{AgentApiOptions.SectionName}:SigningKey must be at least 32 bytes (base64).");
            }
            Key = new SymmetricSecurityKey(bytes);
        }
    }
}
