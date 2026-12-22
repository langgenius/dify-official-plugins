# Jina Reader Datasource Plugin

**Author**: langgenius  
**Version**: 0.0.13\
**Type**: datasource (website_crawl)

## Introduction

This plugin integrates with Jina AI's Reader API to fetch a single web page or PDF URL and convert its content into LLM-friendly markdown for use in AI applications like Dify.

## Features

- **Web Page to Markdown Conversion**: Automatically converts web pages to clean, LLM-friendly markdown
- **PDF Support**: Extract and convert content from PDF documents
- **Clean Content Extraction**: Remove ads, navigation, and other non-content elements

## Setup

### Prerequisites

Before using this plugin:
1. (Optional) Obtain a Jina AI API key for higher rate limits
2. Have target URLs ready for extraction
3. Ensure target websites allow crawling (check robots.txt)

### Configuration Steps

1. **Get a Jina AI API Key** (Optional but Recommended):
   - Visit [Jina AI](https://jina.ai)
   - Sign up for an account
   - Navigate to your dashboard to get your API key
   - Single-page reads work without an API key at the anonymous Reader rate limit.

2. **Configure the Plugin in Dify**:
   - Navigate to the datasource plugins section in Dify
   - Select Jina Reader
   - Enter your **API Key** (optional - leave empty if you don't have one)
   - Click "Save" to store the configuration

## Usage

### Basic Web Page Extraction

To extract content from a single web page:

**Parameters:**
- **URL** (required): The web page URL to extract content from

**Example:**
```
URL: https://example.com/article
```

### PDF Content Extraction

The plugin automatically detects and processes PDF URLs:

**Example:**
```
URL: https://example.com/document.pdf
```

## Parameters Explained

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `url` | string | Yes | - | The web page or PDF URL to read |

Subpage crawling is no longer supported. Existing pipeline configurations with `crawl_sub_pages`, `limit`, or `use_sitemap` remain usable: these obsolete options are ignored, and only the supplied URL is read, with or without an API key. To read additional pages, provide each URL separately.

## Output Format

The plugin returns structured data for the requested page:

```json
{
  "source_url": "https://example.com/page",
  "title": "Page Title",
  "description": "Meta description of the page",
  "content": "Markdown formatted content..."
}
```

## How It Works

1. **URL Processing**: The plugin sends the supplied URL to Jina AI's Reader API
2. **Content Extraction**: The Reader API extracts main content, removing clutter
3. **Markdown Conversion**: Content is converted to clean, structured markdown
4. **Result Delivery**: The plugin returns the processed page as a completed result

## Use Cases

### 1. Knowledge Base Building
Extract individual documentation pages to build knowledge bases:
- Technical documentation sites
- API references
- Help centers

### 2. Research and Analysis
Gather information from multiple web sources:
- News articles
- Blog posts
- Academic papers (PDFs)

### 3. Content Migration
Convert web content for use in AI applications:
- Website content to chatbot knowledge
- Blog posts to training data
- Documentation to Q&A systems

### 4. Competitive Analysis
Monitor and analyze competitor websites:
- Product pages
- Pricing information
- Feature documentation

## Best Practices

1. **Respect Website Policies**:
   - Check robots.txt before crawling
   - Respect rate limits
   - Don't overload servers with excessive requests

2. **API Key Management**:
   - Keep your API key secure
   - Monitor usage to stay within limits
   - Consider upgrading for higher rate limits if needed

3. **Content Quality**:
   - Review extracted content for completeness
   - Verify important information is captured
   - Check for any formatting issues

## Limitations

- **Rate Limits**: Without API key: lower rate limits; With API key: higher limits based on plan
- **JavaScript Content**: Dynamic content may not be fully captured
- **Authentication**: Cannot access password-protected content
- **File Types**: Primarily supports HTML and PDF formats
- **Single-page extraction**: Linked pages and sitemaps are not followed

## Troubleshooting

### Common Issues

1. **Page read fails**:
   - Check if the URL is accessible
   - Verify your API key is valid (if provided)
   - Ensure you haven't exceeded rate limits

2. **Incomplete content extraction**:
   - Some websites may have anti-scraping measures
   - JavaScript-rendered content might not be captured

3. **API key issues**:
   - Verify the API key is correctly entered
   - Check if the key is active and not expired
   - Monitor your usage quota

## Pricing

- **Free Tier**: Works without API key with basic rate limits
- **With API Key**: Higher rate limits and priority processing
- Visit [Jina AI Pricing](https://jina.ai) for current pricing information

## Performance Tips

1. **For Better Results**:
   - Provide specific URLs rather than homepages when possible
   - Use the API key for more reliable service

2. **For PDFs**:
   - Direct PDF URLs work best
   - Large PDFs may take longer to process
   - Ensure PDFs are publicly accessible

## Privacy and Security

- Content is processed through Jina AI's secure infrastructure
- No permanent storage of crawled content by the plugin
- API keys are transmitted securely via HTTPS
- See [Privacy Policy](PRIVACY.md) for detailed information

## Support

For issues or questions:
- Contact: [hello@dify.ai](mailto:hello@dify.ai)
- Jina AI Documentation: [https://jina.ai/reader](https://jina.ai/reader)
- Repository: Check the project repository for updates

## Additional Resources

- [Jina AI Reader Documentation](https://jina.ai/reader)
- [Jina AI API Reference](https://docs.jina.ai)
- [Web Scraping Best Practices](https://jina.ai/blog)

## Updates and Changelog

**Version 0.0.13**
- Allow saving credentials without an API key.
- Remove the retired subpage crawler. Existing configurations now read only the supplied URL.

Last updated: December 2026
