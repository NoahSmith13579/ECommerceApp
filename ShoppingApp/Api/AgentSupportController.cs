using Microsoft.AspNetCore.Mvc;
using ShoppingApp.Models;
using ShoppingApp.Services;

namespace ShoppingApp.Api
{
    /// <summary>Agent tools for policy documents and support tickets (escalation to a human).</summary>
    [Route("api/agent")]
    public class AgentSupportController : AgentApiControllerBase
    {
        private readonly IPolicyDocumentProvider _policies;
        private readonly ISupportTicketService _tickets;

        public AgentSupportController(IPolicyDocumentProvider policies, ISupportTicketService tickets)
        {
            _policies = policies;
            _tickets = tickets;
        }

        /// <summary>The customer-facing policy documents (slug and title).</summary>
        [HttpGet("policies")]
        public IEnumerable<PolicySummaryDto> Policies() =>
            _policies.GetAll().Select(p => new PolicySummaryDto(p.Slug, p.Title));

        /// <summary>One policy document as Markdown.</summary>
        [HttpGet("policies/{slug}")]
        public IActionResult Policy(string slug)
        {
            var policy = _policies.Get(slug);
            return policy == null
                ? Error(StatusCodes.Status404NotFound, "PolicyNotFound", "No policy document with that name.")
                : Ok(new PolicyDto(policy.Slug, policy.Title, policy.Markdown));
        }

        /// <summary>The user's support tickets, newest first.</summary>
        [HttpGet("tickets")]
        public async Task<IEnumerable<TicketDto>> Tickets() =>
            (await _tickets.GetTicketsAsync(UserId)).Select(TicketDto.From);

        /// <summary>Opens a ticket for a human, e.g. when the agent escalates.</summary>
        [HttpPost("tickets")]
        public async Task<IActionResult> CreateTicket(CreateTicketRequest request)
        {
            if (!TryGetIdempotencyKey(out var key, out var keyError))
            {
                return keyError!;
            }

            var result = await _tickets.CreateTicketAsync(UserId, request.Subject, request.Description, request.OrderId,
                request.Priority, ActionSource.Agent, key);
            return result.Error switch
            {
                CreateTicketError.None => Created(new CreateTicketResponse(TicketDto.From(result.Ticket!), result.Replayed), result.Replayed),
                CreateTicketError.OrderNotFound => Error(result.Error, "No order with that number was found on this account."),
                CreateTicketError.IdempotencyKeyReused => Error(result.Error,
                    "This Idempotency-Key was already used for a different request. Use a new key for a new action."),
                CreateTicketError.MissingSubject => Error(result.Error, "Give the ticket a subject."),
                _ => Error(result.Error, "Describe the problem."),
            };
        }
    }
}
