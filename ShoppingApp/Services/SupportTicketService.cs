using Microsoft.EntityFrameworkCore;
using ShoppingApp.Data;
using ShoppingApp.Models;

namespace ShoppingApp.Services
{
    public enum CreateTicketError
    {
        None,
        MissingSubject,
        MissingDescription,
        OrderNotFound,
        /// <summary>The idempotency key was already used for a different request.</summary>
        IdempotencyKeyReused,
    }

    /// <param name="Replayed">True when an earlier call with the same idempotency key created the ticket.</param>
    public record CreateTicketResult(SupportTicket? Ticket, CreateTicketError Error, bool Replayed = false)
    {
        public bool Succeeded => Error == CreateTicketError.None;
    }

    /// <summary>Support tickets for humans. Scoped to a user id.</summary>
    public interface ISupportTicketService
    {
        Task<List<SupportTicket>> GetTicketsAsync(string userId);
        Task<SupportTicket?> GetTicketAsync(string userId, int ticketId);

        /// <summary>
        /// orderId, if given, must be one of the user's orders. With an idempotency key, repeating the
        /// call returns the first ticket instead of opening another.
        /// </summary>
        Task<CreateTicketResult> CreateTicketAsync(string userId, string subject, string description, int? orderId,
            TicketPriority priority, ActionSource source, string? idempotencyKey = null);
    }

    public class SupportTicketService : ISupportTicketService
    {
        private readonly ApplicationDbContext _context;
        private readonly TimeProvider _clock;

        public SupportTicketService(ApplicationDbContext context, TimeProvider clock)
        {
            _context = context;
            _clock = clock;
        }

        public Task<List<SupportTicket>> GetTicketsAsync(string userId) =>
            _context.SupportTickets
                .Where(t => t.UserId == userId)
                .OrderByDescending(t => t.CreatedAt)
                .ThenByDescending(t => t.Id)
                .ToListAsync();

        public Task<SupportTicket?> GetTicketAsync(string userId, int ticketId) =>
            _context.SupportTickets.FirstOrDefaultAsync(t => t.Id == ticketId && t.UserId == userId);

        public Task<CreateTicketResult> CreateTicketAsync(string userId, string subject, string description, int? orderId,
            TicketPriority priority, ActionSource source, string? idempotencyKey = null)
        {
            var key = Idempotency.Normalize(idempotencyKey);
            var fingerprint = Idempotency.Fingerprint(nameof(CreateTicketAsync), subject?.Trim(), description?.Trim(), orderId, priority);
            return DbRetry.ExecuteAsync(_context,
                () => CreateTicketOnceAsync(userId, subject ?? "", description ?? "", orderId, priority, source, key, fingerprint));
        }

        private async Task<CreateTicketResult> CreateTicketOnceAsync(string userId, string subject, string description, int? orderId,
            TicketPriority priority, ActionSource source, string? key, string fingerprint)
        {
            if (key != null)
            {
                var previous = await _context.SupportTickets.FirstOrDefaultAsync(t => t.UserId == userId && t.IdempotencyKey == key);
                if (previous != null)
                {
                    return previous.RequestFingerprint == fingerprint
                        ? new CreateTicketResult(previous, CreateTicketError.None, Replayed: true)
                        : new CreateTicketResult(null, CreateTicketError.IdempotencyKeyReused);
                }
            }

            if (string.IsNullOrWhiteSpace(subject))
            {
                return new CreateTicketResult(null, CreateTicketError.MissingSubject);
            }
            if (string.IsNullOrWhiteSpace(description))
            {
                return new CreateTicketResult(null, CreateTicketError.MissingDescription);
            }
            if (orderId != null && !await _context.Orders.AnyAsync(o => o.Id == orderId && o.UserId == userId))
            {
                return new CreateTicketResult(null, CreateTicketError.OrderNotFound);
            }

            var now = _clock.GetUtcNow().UtcDateTime;
            var ticket = new SupportTicket
            {
                UserId = userId,
                OrderId = orderId,
                Subject = Truncate(subject.Trim(), 150),
                Description = Truncate(description.Trim(), 4000),
                Status = TicketStatus.Open,
                Priority = priority,
                Source = source,
                CreatedAt = now,
                UpdatedAt = now,
                IdempotencyKey = key,
                RequestFingerprint = key == null ? null : fingerprint,
            };
            _context.SupportTickets.Add(ticket);
            await _context.SaveChangesAsync();
            return new CreateTicketResult(ticket, CreateTicketError.None);
        }

        private static string Truncate(string value, int max) => value.Length <= max ? value : value[..max];
    }
}
