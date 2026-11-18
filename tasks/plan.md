# Build plan

A single Python package runs the API, durable jobs, recorder service and publication outbox. SQLite serves the local pilot. The deployment uses PostgreSQL.

1. Media workers accept a trusted local input and write video, thumbnail, time map and reviewer evidence into a task-owned directory. Exercise the full path and inject an invalid input.
2. Recorders deliver completed local windows with source IDs and capture epochs through the same input path. Exercise reconnects with fixture media.
3. Destination workers consume an immutable publication intent after an owner reviews the final media. Record remote proof and park uncertain outcomes. Test against mock transport.
4. The dashboard uses authenticated same-origin JSON endpoints. Verify intake, preview, review, source management and evidence drill-down against a running local service.
5. Measure and package the release. External evidence requires permitted creator footage, platform grants and a measured always-on host.
