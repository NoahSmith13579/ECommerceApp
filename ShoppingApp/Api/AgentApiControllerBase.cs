using System.Security.Claims;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Microsoft.AspNetCore.RateLimiting;
using ShoppingApp.Services;

namespace ShoppingApp.Api
{
    /// <summary>
    /// The error body of every failed agent API call. Error is a stable machine-readable code (for
    /// business rules, the service's error enum member, e.g. "ExceedsRefundable"); the agent maps it to
    /// what it tells the customer. Status codes: 400 malformed request, 401 missing/expired token,
    /// 404 not found (including other users' records), 409 idempotency key reused, 422 refused by a
    /// business rule, 429 rate limited, 503 database waking up. Only 429 and 5xx are worth retrying.
    /// </summary>
    public record AgentError(string Error, string Message, object? Details = null);

    /// <summary>
    /// Base for /api/agent/* controllers: bearer-token auth (never cookies), per-user rate limit,
    /// the user id from the token and the Idempotency-Key header.
    /// </summary>
    [ApiController]
    [Authorize(Policy = AgentApiOptions.AuthorizationPolicy)]
    [EnableRateLimiting(AgentApiOptions.RateLimitPolicy)]
    [Produces("application/json")]
    public abstract class AgentApiControllerBase : ControllerBase
    {
        public const string IdempotencyKeyHeader = "Idempotency-Key";

        /// <summary>The user the token was issued for. The policy guarantees it is present.</summary>
        protected string UserId => UserIdOf(User)!;

        /// <summary>
        /// The user id in an agent token ("sub", which JWT bearer maps to NameIdentifier) — the same claim
        /// UserManager.GetUserId reads for cookie sign-ins.
        /// </summary>
        public static string? UserIdOf(ClaimsPrincipal user) => user.FindFirstValue(ClaimTypes.NameIdentifier);

        /// <summary>
        /// Reads the Idempotency-Key header that every creating call must send. Returns an error result
        /// if it is missing or too long.
        /// </summary>
        protected bool TryGetIdempotencyKey(out string key, out IActionResult? error)
        {
            key = Request.Headers[IdempotencyKeyHeader].ToString().Trim();
            if (key.Length == 0)
            {
                error = Error(StatusCodes.Status400BadRequest, "IdempotencyKeyRequired",
                    $"Send an {IdempotencyKeyHeader} header: one new key per intended action, the same key when retrying it.");
                return false;
            }
            if (key.Length > Idempotency.MaxKeyLength)
            {
                error = Error(StatusCodes.Status400BadRequest, "IdempotencyKeyTooLong",
                    $"{IdempotencyKeyHeader} is at most {Idempotency.MaxKeyLength} characters.");
                return false;
            }
            error = null;
            return true;
        }

        protected ObjectResult Error(int status, string code, string message, object? details = null) =>
            StatusCode(status, new AgentError(code, message, details));

        protected ObjectResult Error<TError>(TError code, string message, object? details = null) where TError : struct, Enum =>
            Error(StatusFor(code.ToString()), code.ToString(), message, details);

        /// <summary>Creating calls answer 201 the first time and 200 when the idempotency key replays.</summary>
        protected ObjectResult Created(object body, bool replayed) =>
            StatusCode(replayed ? StatusCodes.Status200OK : StatusCodes.Status201Created, body);

        private static int StatusFor(string code) => code switch
        {
            _ when code.EndsWith("NotFound") => StatusCodes.Status404NotFound,
            "IdempotencyKeyReused" => StatusCodes.Status409Conflict,
            _ => StatusCodes.Status422UnprocessableEntity,
        };
    }
}
