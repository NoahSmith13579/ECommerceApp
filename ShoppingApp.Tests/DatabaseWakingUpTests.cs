using System.Net;
using System.Net.Http.Json;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Mvc.Testing;
using Microsoft.AspNetCore.TestHost;
using Microsoft.Data.SqlClient;
using Microsoft.EntityFrameworkCore;
using Microsoft.EntityFrameworkCore.Storage;
using Microsoft.Extensions.DependencyInjection;
using ShoppingApp.Api;
using ShoppingApp.Helper;
using ShoppingApp.Models;
using ShoppingApp.Services;

namespace ShoppingApp.Tests;

/// <summary>
/// What a request gets while the serverless database resumes: a 503 to retry, not the error page. The app
/// runs outside Development here, so the exception handler is in place as in production.
/// </summary>
public class DatabaseWakingUpTests : IClassFixture<ShoppingAppFactory>
{
    private readonly ShoppingAppFactory _factory;

    public DatabaseWakingUpTests(ShoppingAppFactory factory)
    {
        _factory = factory;
    }

    public enum Failure { Connection, RetriesUsedUp, RetriesUsedUpWhileSaving, Bug }

    /// <summary>A real SqlException: nothing listens on this port.</summary>
    private static SqlException ConnectionFailure() => Assert.Throws<SqlException>(() =>
    {
        using var connection = new SqlConnection("Server=tcp:127.0.0.1,1;Connect Timeout=1;ConnectRetryCount=0;Encrypt=False;User Id=x;Password=x");
        connection.Open();
    });

    private static Exception Create(Failure failure) => failure switch
    {
        Failure.Connection => ConnectionFailure(),
        Failure.RetriesUsedUp => new RetryLimitExceededException("Retries used up", ConnectionFailure()),
        Failure.RetriesUsedUpWhileSaving => new RetryLimitExceededException("Retries used up",
            new DbUpdateException("Could not save", ConnectionFailure())),
        _ => new InvalidOperationException("A bug"),
    };

    private WebApplicationFactory<Program> FailingApp(Failure failure) => _factory.WithWebHostBuilder(builder =>
        builder.ConfigureTestServices(services =>
        {
            var failing = new FailingServices(Create(failure));
            services.AddScoped<ICatalogService>(_ => failing);
            services.AddScoped<ISupportTicketService>(_ => failing);
        }));

    [Theory]
    [InlineData(Failure.Connection)]
    [InlineData(Failure.RetriesUsedUp)]
    [InlineData(Failure.RetriesUsedUpWhileSaving)]
    public async Task Pages_say_the_database_is_waking_up(Failure failure)
    {
        var (name, _, _) = await _factory.CreateDemoUserAsync();
        using var app = FailingApp(failure);
        var client = app.CreateClient(new WebApplicationFactoryClientOptions { AllowAutoRedirect = false });
        client.DefaultRequestHeaders.Add(TestAuthHandler.UserHeader, name);

        var response = await client.GetAsync("/ProductViewModel");

        Assert.Equal(HttpStatusCode.ServiceUnavailable, response.StatusCode);
        Assert.Equal(TimeSpan.FromSeconds(10), response.Headers.RetryAfter?.Delta);
        Assert.Equal("text/html", response.Content.Headers.ContentType?.MediaType);
        Assert.Contains("Waking up the database", await response.Content.ReadAsStringAsync());
    }

    [Theory]
    [InlineData(Failure.Connection)]
    [InlineData(Failure.RetriesUsedUp)]
    public async Task Agent_api_answers_with_a_retryable_error(Failure failure)
    {
        var (_, userId, _) = await _factory.CreateDemoUserAsync();
        using var app = FailingApp(failure);
        var client = app.CreateClient(new WebApplicationFactoryClientOptions { AllowAutoRedirect = false });
        var token = app.Services.GetRequiredService<IAgentTokenService>().Issue(userId).Token;
        client.DefaultRequestHeaders.Authorization = new("Bearer", token);

        var response = await client.GetAsync("/api/agent/tickets");

        Assert.Equal(HttpStatusCode.ServiceUnavailable, response.StatusCode);
        Assert.Equal(TimeSpan.FromSeconds(10), response.Headers.RetryAfter?.Delta);
        Assert.Equal("DatabaseWakingUp", (await response.Content.ReadFromJsonAsync<AgentError>())?.Error);
    }

    [Fact]
    public async Task Other_failures_still_get_the_error_page()
    {
        var (name, _, _) = await _factory.CreateDemoUserAsync();
        using var app = FailingApp(Failure.Bug);
        var client = app.CreateClient(new WebApplicationFactoryClientOptions { AllowAutoRedirect = false });
        client.DefaultRequestHeaders.Add(TestAuthHandler.UserHeader, name);

        var response = await client.GetAsync("/ProductViewModel");

        Assert.Equal(HttpStatusCode.InternalServerError, response.StatusCode);
        Assert.DoesNotContain("Waking up", await response.Content.ReadAsStringAsync());
    }

    private sealed class FailingServices(Exception exception) : ICatalogService, ISupportTicketService
    {
        public Task<PagedList<Product>> SearchProductsAsync(string? searchString, int? categoryId, int page, int pageSize) => throw exception;
        public Task<List<Category>> GetCategoriesAsync() => throw exception;
        public Task<List<SupportTicket>> GetTicketsAsync(string userId) => throw exception;
        public Task<SupportTicket?> GetTicketAsync(string userId, int ticketId) => throw exception;
        public Task<CreateTicketResult> CreateTicketAsync(string userId, string subject, string description, int? orderId,
            TicketPriority priority, ActionSource source, string? idempotencyKey = null) => throw exception;
    }
}
