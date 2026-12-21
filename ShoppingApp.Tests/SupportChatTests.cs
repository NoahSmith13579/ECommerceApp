using System.Net;
using System.Net.Http.Json;
using System.Text.Json;
using System.Text.RegularExpressions;
using Microsoft.AspNetCore.Hosting;

namespace ShoppingApp.Tests;

/// <summary>The app with the support chat widget turned on (SupportChat:AgentUrl set).</summary>
public class SupportChatAppFactory : ShoppingAppFactory
{
    public const string AgentUrl = "https://agent.example.test";

    protected override void ConfigureWebHost(IWebHostBuilder builder)
    {
        base.ConfigureWebHost(builder);
        // A trailing slash, as an operator might paste it: the widget gets the URL without it.
        builder.UseSetting("SupportChat:AgentUrl", AgentUrl + "/");
    }
}

public class SupportChatTests : IClassFixture<SupportChatAppFactory>, IClassFixture<ShoppingAppFactory>
{
    private readonly SupportChatAppFactory _chatApp;
    private readonly ShoppingAppFactory _plainApp;

    public SupportChatTests(SupportChatAppFactory chatApp, ShoppingAppFactory plainApp)
    {
        _chatApp = chatApp;
        _plainApp = plainApp;
    }

    /// <summary>An attribute of the element with this id, or null when the element or attribute is missing.</summary>
    private static string? Attribute(string html, string name, string elementId = "support-chat-config")
    {
        var element = Regex.Match(html, $"<div id=\"{elementId}\"[^>]*>");
        var match = Regex.Match(element.Value, $"{name}=\"([^\"]*)\"");
        return match.Success ? WebUtility.HtmlDecode(match.Groups[1].Value) : null;
    }

    [Fact]
    public async Task Without_an_agent_url_there_is_no_widget()
    {
        var html = await _plainApp.CreateClientFor("alice").GetStringAsync("/");
        Assert.DoesNotContain("support-chat", html);
    }

    [Fact]
    public async Task A_signed_in_page_carries_what_the_widget_needs()
    {
        var html = await _chatApp.CreateClientFor("alice").GetStringAsync("/");

        Assert.Equal("true", Attribute(html, "data-signed-in", "support-chat"));
        Assert.Equal(SupportChatAppFactory.AgentUrl, Attribute(html, "data-agent-url"));
        Assert.Equal("/api/agent/token", Attribute(html, "data-token-url"));
        Assert.Equal("user-alice", Attribute(html, "data-user-key"));
        Assert.Equal("/Support", Attribute(html, "data-support-url"));
        Assert.False(string.IsNullOrEmpty(Attribute(html, "data-antiforgery")));
        Assert.Contains("/js/support-chat.js", html);
    }

    [Fact]
    public async Task The_antiforgery_token_on_the_page_gets_an_agent_token_for_the_signed_in_user()
    {
        var client = _chatApp.CreateClientFor("alice");
        var html = await client.GetStringAsync("/");

        // What support-chat.js does: POST with the token in the RequestVerificationToken header.
        var request = new HttpRequestMessage(HttpMethod.Post, Attribute(html, "data-token-url"));
        request.Headers.Add("RequestVerificationToken", Attribute(html, "data-antiforgery"));
        var response = await client.SendAsync(request);

        Assert.Equal(HttpStatusCode.OK, response.StatusCode);
        var body = await response.Content.ReadFromJsonAsync<JsonElement>();
        Assert.False(string.IsNullOrEmpty(body.GetProperty("token").GetString()));
        Assert.True(body.GetProperty("expiresAt").GetDateTime() > DateTime.UtcNow);
    }

    [Fact]
    public async Task The_token_endpoint_still_needs_the_antiforgery_token()
    {
        var client = _chatApp.CreateClientFor("alice");
        await client.GetStringAsync("/"); // has the antiforgery cookie, but sends no header
        var response = await client.PostAsync("/api/agent/token", null);
        Assert.Equal(HttpStatusCode.BadRequest, response.StatusCode);
    }

    [Fact]
    public async Task Visitors_are_offered_the_demo_and_get_no_token_material()
    {
        var html = await _chatApp.CreateClientFor(null).GetStringAsync("/");

        Assert.Equal("false", Attribute(html, "data-signed-in", "support-chat"));
        Assert.DoesNotContain("support-chat-config", html);
        Assert.DoesNotContain(SupportChatAppFactory.AgentUrl, html);
        var panel = html[html.IndexOf("id=\"support-chat-panel\"", StringComparison.Ordinal)..];
        Assert.Contains("Try the demo", panel);
    }
}
