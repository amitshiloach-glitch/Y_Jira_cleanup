# Jira Custom Field Usage Reporter

This script reports custom field usage for a single Jira Cloud project so you can
identify fields that are not being used.

## Requirements

- Python 3.8+
- Jira Cloud credentials with permission to browse the project

## Setup

Create an API token in Jira Cloud and export credentials:

```bash
export JIRA_BASE_URL="https://your-domain.atlassian.net"
export JIRA_EMAIL="you@example.com"
export JIRA_API_TOKEN="your_api_token"
```

## Usage

Report usage for all custom fields in a project:

```bash
python jira_custom_field_usage.py --project-key ABC --format csv --output custom_field_usage.csv
```

List only unused fields:

```bash
python jira_custom_field_usage.py --project-key ABC --only-unused
```

Generate JSON output with metadata:

```bash
python jira_custom_field_usage.py --project-key ABC --format json --output custom_field_usage.json
```

## Notes

- Usage is calculated as the number of issues in the project where the field is
  not empty.
- The script uses the `cf[ID]` JQL reference for custom fields to avoid name
  collisions or quoting issues.
- Large projects or many fields may take time due to one search request per field.
