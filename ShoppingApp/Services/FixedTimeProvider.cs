namespace ShoppingApp.Services
{
    /// <summary>A clock that always shows the same instant: for replayed evals, never for a real shop.</summary>
    public sealed class FixedTimeProvider : TimeProvider
    {
        private readonly DateTimeOffset _now;

        public FixedTimeProvider(DateTimeOffset now)
        {
            _now = now.ToUniversalTime();
        }

        public override DateTimeOffset GetUtcNow() => _now;

        public override TimeZoneInfo LocalTimeZone => TimeZoneInfo.Utc;
    }
}
