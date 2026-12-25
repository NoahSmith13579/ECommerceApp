using Microsoft.Data.SqlClient;
using Microsoft.EntityFrameworkCore.Storage;
using ShoppingApp.Api;

namespace ShoppingApp.Data
{
    /// <summary>
    /// Graceful fallback while a serverless Azure SQL database resumes from auto-pause: a 503 to retry
    /// instead of an error. Must be added after UseExceptionHandler, which would otherwise see the exception
    /// first and answer with the error page.
    /// </summary>
    public class DatabaseWakingUpMiddleware
    {
        private readonly RequestDelegate _next;
        private readonly ILogger<DatabaseWakingUpMiddleware> _logger;

        public DatabaseWakingUpMiddleware(RequestDelegate next, ILogger<DatabaseWakingUpMiddleware> logger)
        {
            _next = next;
            _logger = logger;
        }

        public async Task InvokeAsync(HttpContext context)
        {
            try
            {
                await _next(context);
            }
            // EF's retry strategy throws RetryLimitExceededException when the database is still not back
            // after its last retry. Once a response has started it can't be replaced.
            catch (Exception ex) when (ex is SqlException or RetryLimitExceededException && !context.Response.HasStarted)
            {
                _logger.LogWarning(ex, "Database warming up after idle...");

                context.Response.StatusCode = StatusCodes.Status503ServiceUnavailable;
                context.Response.Headers.RetryAfter = "10";
                if (context.Request.Path.StartsWithSegments("/api"))
                {
                    // The agent's client retries 503s with backoff.
                    await context.Response.WriteAsJsonAsync(new AgentError("DatabaseWakingUp", "The database is resuming; retry shortly."));
                    return;
                }
                context.Response.ContentType = "text/html; charset=utf-8";
                await context.Response.WriteAsync(@"
            <html><head><meta http-equiv='refresh' content='10'></head>
            <body style='font-family:sans-serif;text-align:center;margin-top:20vh;'>
                <h2> Waking up the database...</h2>
                <p>Please wait a few seconds and refresh the page.</p>
            </body></html>");
            }
        }
    }
}
