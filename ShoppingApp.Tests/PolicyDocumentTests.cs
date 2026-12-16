using ShoppingApp.Services;

namespace ShoppingApp.Tests;

/// <summary>
/// The customer-facing documents (and the agent, which reads them) must state the same numbers
/// the services enforce. Change ShopPolicy and the documents together.
/// </summary>
public class PolicyDocumentTests
{
    private static readonly ShopPolicy Policy = new();

    private static PolicyDocumentProvider Documents()
    {
        var dir = AppContext.BaseDirectory;
        while (dir != null && !Directory.Exists(Path.Combine(dir, "ShoppingApp", "Policies")))
        {
            dir = Path.GetDirectoryName(dir);
        }
        Assert.NotNull(dir);
        return new PolicyDocumentProvider(Path.Combine(dir!, "ShoppingApp", "Policies"));
    }

    private static string Text(string slug) => Documents().Get(slug)?.Markdown ?? throw new Exception($"Missing policy '{slug}'");

    [Fact]
    public void All_four_documents_exist_in_reading_order()
    {
        Assert.Equal(new[] { "returns", "refunds", "shipping", "cancellations" }, Documents().GetAll().Select(d => d.Slug));
    }

    [Fact]
    public void Returns_document_states_window_and_final_sale_categories()
    {
        var text = Text("returns");
        Assert.Contains($"{Policy.ReturnWindowDays} days of delivery", text);
        Assert.All(Policy.FinalSaleCategories, c => Assert.Contains(c, text));
        Assert.Contains("damaged", text);
        Assert.Contains("wrong item", text);
    }

    [Fact]
    public void Refunds_document_states_auto_approve_limit()
    {
        var text = Text("refunds");
        Assert.Contains($"${Policy.RefundAutoApproveLimit:0} or less", text);
        Assert.Contains($"over ${Policy.RefundAutoApproveLimit:0}", text);
    }

    [Fact]
    public void Shipping_document_states_delivery_time_and_lost_parcel_threshold()
    {
        var text = Text("shipping");
        Assert.Contains($"{Policy.StandardDeliveryMinDays}–{Policy.StandardDeliveryMaxDays} business days", text);
        Assert.Contains($"more than {Policy.LostPackageDaysAfterEstimate} days past its estimated delivery date", text);
    }
}
