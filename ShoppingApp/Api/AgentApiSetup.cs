using System.Threading.RateLimiting;
using Microsoft.AspNetCore.Authentication.JwtBearer;
using Microsoft.AspNetCore.Mvc;
using Microsoft.AspNetCore.RateLimiting;
using Microsoft.IdentityModel.Tokens;
using ShoppingApp.Services;

namespace ShoppingApp.Api
{
    /// <summary>
    /// Wires up the agent API: bearer-token authentication (only for /api/agent/*; cookies never
    /// authenticate it, so it cannot be driven by cross-site requests), a per-user rate limit, the
    /// eval endpoint's options and the JSON error shape for invalid requests.
    /// </summary>
    public static class AgentApiSetup
    {
        public static IServiceCollection AddAgentApi(this IServiceCollection services, IConfiguration configuration)
        {
            var section = configuration.GetSection(AgentApiOptions.SectionName);
            services.Configure<AgentApiOptions>(section);
            services.Configure<EvalOptions>(configuration.GetSection(EvalOptions.SectionName));

            var signingKey = new AgentSigningKey(section[nameof(AgentApiOptions.SigningKey)]);
            services.AddSingleton(signingKey);
            services.AddSingleton<IAgentTokenService, AgentTokenService>();

            services.AddAuthentication()
                .AddJwtBearer(AgentApiOptions.AuthenticationScheme, options =>
                {
                    options.TokenValidationParameters = new TokenValidationParameters
                    {
                        ValidIssuer = AgentApiOptions.Issuer,
                        ValidAudience = AgentApiOptions.Audience,
                        IssuerSigningKey = signingKey.Key,
                        ValidAlgorithms = new[] { SecurityAlgorithms.HmacSha256 },
                        ClockSkew = TimeSpan.FromSeconds(30),
                    };
                });

            // With a fixed clock (replayed evals) tokens are issued at that instant, long expired by the system
            // clock, so their lifetime is checked against the fixed one. Otherwise the default check applies.
            services.AddOptions<JwtBearerOptions>(AgentApiOptions.AuthenticationScheme)
                .Configure<TimeProvider>((options, clock) =>
                {
                    if (clock is FixedTimeProvider)
                    {
                        options.TokenValidationParameters.LifetimeValidator = (notBefore, expires, _, _) =>
                        {
                            var now = clock.GetUtcNow().UtcDateTime;
                            return notBefore <= now && now < expires;
                        };
                    }
                });

            services.AddAuthorization(options =>
            {
                options.AddPolicy(AgentApiOptions.AuthorizationPolicy, policy => policy
                    .AddAuthenticationSchemes(AgentApiOptions.AuthenticationScheme)
                    .RequireAuthenticatedUser()
                    .RequireClaim(AgentApiOptions.ScopeClaim, AgentApiOptions.ScopeValue));
            });

            services.Configure<RateLimiterOptions>(options =>
            {
                var perMinute = section.GetValue(nameof(AgentApiOptions.RequestsPerMinute), new AgentApiOptions().RequestsPerMinute);
                options.AddPolicy(AgentApiOptions.RateLimitPolicy, context =>
                    RateLimitPartition.GetFixedWindowLimiter(
                        // Authentication has run by now, so the partition is the user the token names.
                        AgentApiControllerBase.UserIdOf(context.User) ?? context.Connection.RemoteIpAddress?.ToString() ?? "unknown",
                        _ => new FixedWindowRateLimiterOptions { PermitLimit = perMinute, Window = TimeSpan.FromMinutes(1) }));
                options.OnRejected = (context, _) =>
                {
                    if (context.HttpContext.Request.Path.StartsWithSegments("/api/agent"))
                    {
                        context.HttpContext.Response.Headers.RetryAfter = "60";
                    }
                    return ValueTask.CompletedTask;
                };
            });

            // [ApiController] model-binding failures use the same error shape as business-rule errors.
            services.Configure<ApiBehaviorOptions>(options =>
            {
                options.InvalidModelStateResponseFactory = context =>
                {
                    var details = context.ModelState
                        .Where(e => e.Value?.Errors.Count > 0)
                        .ToDictionary(e => e.Key, e => e.Value!.Errors.Select(x => x.ErrorMessage).ToArray());
                    return new BadRequestObjectResult(new AgentError("InvalidRequest", "The request is not valid.", details));
                };
            });

            return services;
        }
    }
}
