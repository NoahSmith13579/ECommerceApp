using Markdig;
using Microsoft.AspNetCore.Mvc;
using ShoppingApp.Services;

namespace ShoppingApp.Controllers
{
    /// <summary>Public policy pages, rendered from Policies/*.md.</summary>
    public class HelpController : Controller
    {
        private static readonly MarkdownPipeline Pipeline = new MarkdownPipelineBuilder().DisableHtml().Build();

        private readonly IPolicyDocumentProvider _documents;

        public HelpController(IPolicyDocumentProvider documents)
        {
            _documents = documents;
        }

        [HttpGet]
        public IActionResult Index()
        {
            return View(_documents.GetAll());
        }

        [HttpGet]
        public IActionResult Policy(string id)
        {
            var document = _documents.Get(id);
            if (document == null)
            {
                return NotFound();
            }

            ViewData["Title"] = document.Title;
            ViewData["Html"] = Markdown.ToHtml(document.Markdown, Pipeline);
            return View(_documents.GetAll());
        }
    }
}
