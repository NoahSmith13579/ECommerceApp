using System.Globalization;
using System.Security.Cryptography;
using System.Text;
using Microsoft.Data.SqlClient;
using Microsoft.Data.Sqlite;
using Microsoft.EntityFrameworkCore;
using ShoppingApp.Data;

namespace ShoppingApp.Services
{
    /// <summary>
    /// A row created by an action that accepts an idempotency key. Repeating the action with the same
    /// key returns the row created the first time instead of creating another. A unique index on the
    /// key (per user or per order) makes this hold under concurrent retries too.
    /// </summary>
    public interface IIdempotentResource
    {
        /// <summary>Caller-chosen key, unique per user (per order for refunds).</summary>
        string? IdempotencyKey { get; set; }

        /// <summary>Hash of the request that created the row; a reused key with a different request is rejected.</summary>
        string? RequestFingerprint { get; set; }
    }

    public static class Idempotency
    {
        public const int MaxKeyLength = 64;

        /// <summary>Stable SHA-256 of the request's parameters, formatted with the invariant culture.</summary>
        public static string Fingerprint(params object?[] parts)
        {
            var canonical = string.Join("\u001f", parts.Select(p => Convert.ToString(p, CultureInfo.InvariantCulture) ?? "∅"));
            return Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(canonical)));
        }

        /// <summary>Blank keys mean "not idempotent"; keys are trimmed and must fit the column.</summary>
        public static string? Normalize(string? key)
        {
            if (string.IsNullOrWhiteSpace(key))
            {
                return null;
            }
            key = key.Trim();
            if (key.Length > MaxKeyLength)
            {
                throw new ArgumentException($"Idempotency keys are at most {MaxKeyLength} characters.", nameof(key));
            }
            return key;
        }
    }

    /// <summary>
    /// Retries a read-decide-write unit of work when it loses a race: an optimistic-concurrency
    /// conflict or a unique-index violation (e.g. two requests with the same idempotency key).
    /// Each attempt starts from a clean change tracker so decisions are re-made on fresh data.
    /// Exponential backoff with jitter. Transient SQL Server errors are retried separately by
    /// EF's execution strategy inside each SaveChanges.
    /// </summary>
    public static class DbRetry
    {
        public const int MaxAttempts = 4;
        private static readonly TimeSpan BaseDelay = TimeSpan.FromMilliseconds(25);

        public static async Task<T> ExecuteAsync<T>(ApplicationDbContext context, Func<Task<T>> work)
        {
            for (int attempt = 1; ; attempt++)
            {
                try
                {
                    return await work();
                }
                catch (DbUpdateException ex) when (attempt < MaxAttempts && IsRetryable(ex))
                {
                    context.ChangeTracker.Clear();
                    var backoff = BaseDelay * Math.Pow(2, attempt - 1);
                    var jitter = TimeSpan.FromMilliseconds(Random.Shared.Next(0, (int)BaseDelay.TotalMilliseconds));
                    await Task.Delay(backoff + jitter);
                }
            }
        }

        public static bool IsRetryable(DbUpdateException ex) =>
            ex is DbUpdateConcurrencyException || IsUniqueViolation(ex);

        private static bool IsUniqueViolation(DbUpdateException ex) => ex.InnerException switch
        {
            // SQLITE_CONSTRAINT_UNIQUE / SQLITE_CONSTRAINT_PRIMARYKEY
            SqliteException sqlite => sqlite.SqliteErrorCode == 19 && sqlite.SqliteExtendedErrorCode is 2067 or 1555,
            // Cannot insert duplicate key row (unique index) / Violation of UNIQUE KEY constraint
            SqlException sql => sql.Number is 2601 or 2627,
            _ => false,
        };
    }
}
