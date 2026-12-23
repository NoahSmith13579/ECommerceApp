namespace ShoppingApp.Services
{
    /// <param name="Slug">File name without extension, e.g. "returns".</param>
    /// <param name="Title">The document's first "# " heading.</param>
    public record PolicyDocument(string Slug, string Title, string Markdown);

    /// <summary>The customer-facing policy documents in Policies/*.md, loaded once at startup.</summary>
    public interface IPolicyDocumentProvider
    {
        IReadOnlyList<PolicyDocument> GetAll();
        PolicyDocument? Get(string slug);
    }

    public class PolicyDocumentProvider : IPolicyDocumentProvider
    {
        private static readonly string[] Order = { "returns", "refunds", "shipping", "cancellations" };

        private readonly IReadOnlyList<PolicyDocument> _documents;

        public PolicyDocumentProvider(IWebHostEnvironment environment)
            : this(Path.Combine(environment.ContentRootPath, "Policies"))
        {
        }

        public PolicyDocumentProvider(string directory)
        {
            _documents = Directory.Exists(directory)
                ? Directory.GetFiles(directory, "*.md")
                    .Select(Load)
                    .OrderBy(d => Array.IndexOf(Order, d.Slug) is var i && i < 0 ? int.MaxValue : i)
                    .ThenBy(d => d.Slug)
                    .ToList()
                : new List<PolicyDocument>();
        }

        public IReadOnlyList<PolicyDocument> GetAll() => _documents;

        public PolicyDocument? Get(string slug) =>
            _documents.FirstOrDefault(d => string.Equals(d.Slug, slug, StringComparison.OrdinalIgnoreCase));

        private static PolicyDocument Load(string path)
        {
            // The same text whether git checked the file out with Windows or Unix line endings.
            var markdown = File.ReadAllText(path).ReplaceLineEndings("\n");
            var title = markdown.Split('\n')
                .Select(l => l.Trim())
                .FirstOrDefault(l => l.StartsWith("# "))?[2..].Trim()
                ?? Path.GetFileNameWithoutExtension(path);
            return new PolicyDocument(Path.GetFileNameWithoutExtension(path).ToLowerInvariant(), title, markdown);
        }
    }
}
