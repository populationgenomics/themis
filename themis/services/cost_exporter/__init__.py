"""The morning report of the workspace-spend monitor.

Each producer of Anthropic spend exports its own usage to Cloud Monitoring (`docs/design/cost-monitoring.md`). The
report reads every producer's spend back from those metrics and posts it to Slack, as one Cloud Run Job.
"""
