# Feishu

Feishu group bot.

## Features
- Send Group Message: Sending a group message on Feishu via the webhook of group bot.
- Send Group Card: Sending a card, with a title, formatted text and links, the same way.
- Both can sign the message, for a bot that verifies signatures.
- Plugin and tool labels are available in English, Simplified Chinese, Japanese, and Korean.

## Setup

This plugin requires Dify 1.7.1 or later.

1. Install this plugin from the Dify Marketplace.
2. Open the plugin settings in Dify.
3. Save the configuration.

## Usage
Add the Feishu tools to an agent or workflow, fill in the required inputs, and run the node to call the upstream service.

The webhook key is the last part of the bot's webhook URL. If the bot verifies signatures, fill in `Signing Secret` too.
In a workflow, keep both in secret environment variables and refer to them in the node.

Both tools return the variables `success` and `error`. Feishu can refuse a message, for example for a wrong signature or
a missing keyword; turn on `Fail on Error` to fail the node then, so its retries and error handling apply.

## Privacy
This plugin sends the inputs required by the selected operation to the upstream service. Review the upstream service's privacy policy before use.
