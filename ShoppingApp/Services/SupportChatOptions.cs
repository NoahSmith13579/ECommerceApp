namespace ShoppingApp.Services
{
    /// <summary>
    /// The support chat widget (Views/Shared/_SupportChat.cshtml, wwwroot/js/support-chat.js). The browser
    /// talks to the Python support-agent service directly, with an agent token from POST /api/agent/token.
    /// </summary>
    public class SupportChatOptions
    {
        public const string SectionName = "SupportChat";

        /// <summary>
        /// Base URL of the support-agent service, e.g. https://support-agent.example.azurecontainerapps.io.
        /// Empty: no widget, so the shop runs without the agent (tests, local development, before it is deployed).
        /// The agent service must list this shop's origin in SUPPORT_AGENT_ALLOWED_ORIGINS.
        /// </summary>
        public string? AgentUrl { get; set; }

        public bool Enabled => !string.IsNullOrWhiteSpace(AgentUrl);
    }
}
