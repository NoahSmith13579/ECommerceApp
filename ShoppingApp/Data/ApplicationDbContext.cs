using Microsoft.AspNetCore.Identity.EntityFrameworkCore;
using Microsoft.EntityFrameworkCore;
using Microsoft.EntityFrameworkCore.Storage.ValueConversion;
using ShoppingApp.Models;

namespace ShoppingApp.Data
{
    public class ApplicationDbContext : IdentityDbContext<ApplicationUser>
    {

        public ApplicationDbContext(DbContextOptions<ApplicationDbContext> options)
            : base(options)
        {
        }

        public DbSet<Category> Categories { get; set; } = default!;
        public DbSet<Order> Orders { get; set; }
        public DbSet<Product> Products { get; set; }
        public DbSet<CartItem> ShoppingCartItems { get; set; }

        public DbSet<OrderItem> OrderItems { get; set; }

        public DbSet<ShoppingCart> ShoppingCarts { get; set; }
        public DbSet<Address> Addresses { get; set; }

        public DbSet<OrderStatusEvent> OrderStatusEvents { get; set; } = default!;
        public DbSet<Shipment> Shipments { get; set; } = default!;
        public DbSet<ShipmentItem> ShipmentItems { get; set; } = default!;
        public DbSet<ShipmentEvent> ShipmentEvents { get; set; } = default!;
        public DbSet<ReturnRequest> ReturnRequests { get; set; } = default!;
        public DbSet<ReturnItem> ReturnItems { get; set; } = default!;
        public DbSet<Refund> Refunds { get; set; } = default!;
        public DbSet<SupportTicket> SupportTickets { get; set; } = default!;

        protected override void OnModelCreating(ModelBuilder modelBuilder)
        {

            base.OnModelCreating(modelBuilder);
            modelBuilder.Entity<Category>().ToTable(nameof(Category));
            modelBuilder.Entity<Order>().ToTable(nameof(Order));
            modelBuilder.Entity<Product>().ToTable(nameof(Product));
            modelBuilder.Entity<ShoppingCart>().ToTable(nameof(ShoppingCart));
            modelBuilder.Entity<CartItem>().ToTable(nameof(CartItem));
            modelBuilder.Entity<Address>().ToTable(nameof(Address));
            modelBuilder.Entity<OrderItem>().ToTable(nameof(OrderItem));

            modelBuilder.Entity<OrderStatusEvent>().ToTable(nameof(OrderStatusEvent));
            modelBuilder.Entity<Shipment>().ToTable(nameof(Shipment));
            modelBuilder.Entity<ShipmentItem>().ToTable(nameof(ShipmentItem));
            modelBuilder.Entity<ShipmentEvent>().ToTable(nameof(ShipmentEvent));
            modelBuilder.Entity<ReturnRequest>().ToTable(nameof(ReturnRequest));
            modelBuilder.Entity<ReturnItem>().ToTable(nameof(ReturnItem));
            modelBuilder.Entity<Refund>().ToTable(nameof(Refund));
            modelBuilder.Entity<SupportTicket>().ToTable(nameof(SupportTicket));

            modelBuilder.Entity<ReturnRequest>()
                .HasOne<ApplicationUser>().WithMany().HasForeignKey(r => r.UserId);
            modelBuilder.Entity<SupportTicket>()
                .HasOne<ApplicationUser>().WithMany().HasForeignKey(t => t.UserId);
            modelBuilder.Entity<Shipment>()
                .HasIndex(s => s.TrackingNumber);

            // Idempotency keys are unique per user (per order for refunds), so a retried action
            // can never create a second row, even when two retries race.
            modelBuilder.Entity<Order>().HasIndex(o => new { o.UserId, o.IdempotencyKey }).IsUnique();
            modelBuilder.Entity<ReturnRequest>().HasIndex(r => new { r.UserId, r.IdempotencyKey }).IsUnique();
            modelBuilder.Entity<SupportTicket>().HasIndex(t => new { t.UserId, t.IdempotencyKey }).IsUnique();
            modelBuilder.Entity<Refund>().HasIndex(r => new { r.OrderId, r.IdempotencyKey }).IsUnique();

            var cascadeFKs = modelBuilder.Model.GetEntityTypes()
       .SelectMany(t => t.GetForeignKeys())
       .Where(fk => !fk.IsOwnership && fk.DeleteBehavior == DeleteBehavior.Cascade);

            foreach (var fk in cascadeFKs)
                fk.DeleteBehavior = DeleteBehavior.ClientCascade;


            var decimalProps = modelBuilder.Model
                .GetEntityTypes()
                .SelectMany(t => t.GetProperties())
                .Where(p => (System.Nullable.GetUnderlyingType(p.ClrType) ?? p.ClrType) == typeof(decimal));

            foreach (var property in decimalProps)
            {
                property.SetPrecision(18);
                property.SetScale(2);
            }

            // All timestamps are UTC. Databases drop DateTime.Kind, so mark values read back as UTC;
            // otherwise they serialize without a "Z" and compare inconsistently with new values.
            var utc = new ValueConverter<DateTime, DateTime>(
                v => v, v => DateTime.SpecifyKind(v, DateTimeKind.Utc));
            var utcNullable = new ValueConverter<DateTime?, DateTime?>(
                v => v, v => v.HasValue ? DateTime.SpecifyKind(v.Value, DateTimeKind.Utc) : v);
            foreach (var property in modelBuilder.Model.GetEntityTypes().SelectMany(t => t.GetProperties()))
            {
                if (property.ClrType == typeof(DateTime))
                    property.SetValueConverter(utc);
                else if (property.ClrType == typeof(DateTime?))
                    property.SetValueConverter(utcNullable);
            }

            // Store every enum as its name, e.g. "Delivered" rather than 4.
            var enumProps = modelBuilder.Model
                .GetEntityTypes()
                .SelectMany(t => t.GetProperties())
                .Where(p => (System.Nullable.GetUnderlyingType(p.ClrType) ?? p.ClrType).IsEnum);

            foreach (var property in enumProps)
            {
                var enumType = System.Nullable.GetUnderlyingType(property.ClrType) ?? property.ClrType;
                var converterType = typeof(EnumToStringConverter<>).MakeGenericType(enumType);
                property.SetValueConverter((ValueConverter)Activator.CreateInstance(converterType, new object?[] { null })!);
                property.SetMaxLength(32);
            }
        }
    }
}
