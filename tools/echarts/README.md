# ECharts Chart Generator

ECharts Chart Generator is a tool for generating statistical ECharts charts like bar chart, line chart, pie chart, etc.

## Features
- Linear Chart.
- Bar Chart.
- Pie Chart.

## Setup
1. Install this plugin from the Dify Marketplace.
2. Open the plugin settings in Dify.
3. Save the configuration.

## Usage
Add the ECharts Chart Generator tools to an agent or workflow, fill in the required inputs, and run the node to call the upstream service.

For bar and line charts, enter semicolon-separated labels in `x_axis` and semicolon-separated finite numbers in `data`, with one label per value. If either input is blank, the counts differ, or a value is not a finite number, the tool returns a text message instead of generating a chart.

## Privacy
This plugin sends the inputs required by the selected operation to the upstream service. Review the upstream service's privacy policy before use.
