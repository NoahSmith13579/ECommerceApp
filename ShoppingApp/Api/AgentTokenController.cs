using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Identity;
using Microsoft.AspNetCore.Mvc;
using ShoppingApp.Data;
using ShoppingApp.Services;

namespace ShoppingApp.Api
{
    /// <summary>
    /// The token handshake. The signed-in browser (cookie + antiforgery token) asks for a short-lived
    /// agent token and hands it to the agent service, which sends it on every /api/agent/* call.
    /// The agent never sees the user's cookie or password, and the token only works for this user.
    /// </summary>
    [Authorize]
    [Route("api/agent/token")]
    public class AgentTokenController : Controller
    {
        private readonly IAgentTokenService _tokens;
        private readonly UserManager<ApplicationUser> _userManager;

        public AgentTokenController(IAgentTokenService tokens, UserManager<ApplicationUser> userManager)
        {
            _tokens = tokens;
            _userManager = userManager;
        }

        /// <summary>
        /// Send the antiforgery token in the RequestVerificationToken header (or as a form field).
        /// Returns { token, expiresAt }.
        /// </summary>
        [HttpPost]
        [ValidateAntiForgeryToken]
        public IActionResult Issue()
        {
            var userId = _userManager.GetUserId(User);
            if (string.IsNullOrEmpty(userId))
            {
                return Unauthorized();
            }
            Response.Headers.CacheControl = "no-store";
            return Ok(_tokens.Issue(userId));
        }
    }
}
