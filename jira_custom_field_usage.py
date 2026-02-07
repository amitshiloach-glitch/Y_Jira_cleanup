#!/usr/bin/env python3
import argparse
import base64
import csv
import datetime
import json
import os
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class JiraClient:
    def __init__(self, base_url, email, api_token, timeout, page_size, max_retries):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.page_size = page_size
        self.max_retries = max_retries
        auth_bytes = f"{email}:{api_token}".encode("utf-8")
        auth_header = base64.b64encode(auth_bytes).decode("utf-8")
        self.headers = {
            "Authorization": f"Basic {auth_header}",
            "Accept": "application/json",
            "User-Agent": "jira-custom-field-usage/1.0",
        }

    def request_json(self, path, params=None):
        url = f"{self.base_url}{path}"
        if params:
            url = f"{url}?{urlencode(params, doseq=True)}"
        request = Request(url, headers=self.headers)
        last_error = None
        for attempt in range(self.max_retries):
            try:
                with urlopen(request, timeout=self.timeout) as response:
                    payload = response.read()
                if not payload:
                    return {}
                return json.loads(payload.decode("utf-8"))
            except HTTPError as error:
                last_error = error
                if error.code in RETRYABLE_STATUS:
                    time.sleep(self._retry_wait_seconds(error, attempt))
                    continue
                body = error.read().decode("utf-8", "ignore")
                raise RuntimeError(
                    f"Jira API error {error.code} for {url}: {body}"
                ) from error
            except URLError as error:
                last_error = error
                time.sleep(self._retry_wait_seconds(None, attempt))
        raise RuntimeError("Jira API request failed after retries") from last_error

    def _retry_wait_seconds(self, error, attempt):
        if error is not None:
            retry_after = error.headers.get("Retry-After")
            if retry_after:
                try:
                    return max(1, int(retry_after))
                except ValueError:
                    pass
        return min(60, 2**attempt)

    def get_project(self, project_key):
        return self.request_json(f"/rest/api/3/project/{project_key}")

    def search_count(self, jql):
        data = self.request_json(
            "/rest/api/3/search",
            params={"jql": jql, "maxResults": 0, "fields": "none"},
        )
        return int(data.get("total", 0))

    def get_fields_for_project(self, project_id):
        start_at = 0
        fields = []
        while True:
            data = self.request_json(
                "/rest/api/3/field/search",
                params={
                    "projectIds": project_id,
                    "startAt": start_at,
                    "maxResults": self.page_size,
                },
            )
            values = data.get("values") or data.get("fields") or []
            fields.extend(values)
            if data.get("isLast"):
                break
            total = data.get("total")
            if total is not None and start_at + self.page_size >= total:
                break
            if not values:
                break
            start_at += self.page_size
        return fields


def parse_args():
    parser = argparse.ArgumentParser(
        description="Report Jira Cloud custom field usage for a project."
    )
    parser.add_argument("--project-key", required=True, help="Jira project key.")
    parser.add_argument(
        "--base-url",
        default=os.getenv("JIRA_BASE_URL"),
        help="Jira Cloud base URL (or set JIRA_BASE_URL).",
    )
    parser.add_argument(
        "--email",
        default=os.getenv("JIRA_EMAIL"),
        help="Jira account email (or set JIRA_EMAIL).",
    )
    parser.add_argument(
        "--api-token",
        default=os.getenv("JIRA_API_TOKEN"),
        help="Jira API token (or set JIRA_API_TOKEN).",
    )
    parser.add_argument(
        "--format",
        choices=("csv", "json"),
        default="csv",
        help="Output format.",
    )
    parser.add_argument(
        "--output",
        help="Write output to this path instead of stdout.",
    )
    parser.add_argument(
        "--only-unused",
        action="store_true",
        help="Show only fields with zero usage.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="Limit the number of custom fields processed.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=30,
        help="HTTP timeout in seconds.",
    )
    parser.add_argument(
        "--page-size",
        type=int,
        default=50,
        help="Page size for field search.",
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=5,
        help="Maximum retry attempts for API calls.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print progress messages to stderr.",
    )
    return parser.parse_args()


def is_custom_field(field):
    field_id = field.get("id", "")
    if field_id.startswith("customfield_"):
        return True
    schema = field.get("schema") or {}
    return schema.get("custom") is not None


def jql_reference_for(field):
    field_id = field.get("id", "")
    match = re.match(r"customfield_(\d+)", field_id)
    if match:
        return f"cf[{match.group(1)}]"
    for clause_name in field.get("clauseNames") or []:
        if re.match(r"^cf\[\d+\]$", clause_name):
            return clause_name
    field_name = field.get("name", "Unknown Field")
    escaped = field_name.replace("\\", "\\\\").replace('"', '\\"')
    return f"\"{escaped}\""


def build_rows(fields, project_key, total_issues, client, verbose):
    rows = []
    total_fields = len(fields)
    for index, field in enumerate(fields, start=1):
        jql_field = jql_reference_for(field)
        jql = f'project="{project_key}" AND {jql_field} is not EMPTY'
        if verbose:
            print(
                f"[{index}/{total_fields}] Counting usage for {field.get('name')}",
                file=sys.stderr,
            )
        count = client.search_count(jql)
        usage_percent = (count / total_issues * 100) if total_issues else 0.0
        schema = field.get("schema") or {}
        rows.append(
            {
                "field_id": field.get("id", ""),
                "field_name": field.get("name", ""),
                "field_type": schema.get("custom") or schema.get("type") or "",
                "usage_count": count,
                "usage_percent": usage_percent,
                "jql_field": jql_field,
            }
        )
    return rows


def write_csv(rows, output_handle):
    fieldnames = [
        "field_id",
        "field_name",
        "field_type",
        "usage_count",
        "usage_percent",
        "jql_field",
    ]
    writer = csv.DictWriter(output_handle, fieldnames=fieldnames)
    writer.writeheader()
    for row in rows:
        formatted = dict(row)
        formatted["usage_percent"] = f"{row['usage_percent']:.2f}"
        writer.writerow(formatted)


def write_json(payload, output_handle):
    json.dump(payload, output_handle, indent=2)
    output_handle.write("\n")


def main():
    args = parse_args()
    missing = []
    if not args.base_url:
        missing.append("JIRA_BASE_URL or --base-url")
    if not args.email:
        missing.append("JIRA_EMAIL or --email")
    if not args.api_token:
        missing.append("JIRA_API_TOKEN or --api-token")
    if missing:
        print(
            "Missing required credentials: " + ", ".join(missing),
            file=sys.stderr,
        )
        return 1

    client = JiraClient(
        args.base_url, args.email, args.api_token, args.timeout, args.page_size, args.max_retries
    )
    project = client.get_project(args.project_key)
    project_key = project.get("key", args.project_key)
    project_id = project.get("id")
    if not project_id:
        print("Unable to resolve project ID.", file=sys.stderr)
        return 1

    total_issues = client.search_count(f'project="{project_key}"')
    fields = client.get_fields_for_project(project_id)
    custom_fields = [field for field in fields if is_custom_field(field)]
    if args.limit:
        custom_fields = custom_fields[: args.limit]

    rows = build_rows(custom_fields, project_key, total_issues, client, args.verbose)
    if args.only_unused:
        rows = [row for row in rows if row["usage_count"] == 0]

    rows = sorted(rows, key=lambda row: (row["usage_count"], row["field_name"].lower()))
    payload = {
        "project_key": project_key,
        "project_id": project_id,
        "total_issues": total_issues,
        "generated_at": datetime.datetime.utcnow().replace(microsecond=0).isoformat()
        + "Z",
        "fields": rows,
    }

    if args.output:
        with open(args.output, "w", encoding="utf-8", newline="") as output_handle:
            if args.format == "json":
                write_json(payload, output_handle)
            else:
                write_csv(rows, output_handle)
    else:
        if args.format == "json":
            write_json(payload, sys.stdout)
        else:
            write_csv(rows, sys.stdout)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
