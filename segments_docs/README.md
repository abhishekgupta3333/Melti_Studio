# Segments

One JSON per segment:

```
{
  "id": "health_watchers",
  "name": "Health Watchers",
  "info": "Free text: who they are, cities, traits, tone, dos and don'ts."
}
```

The `info` string is sent verbatim to the agent, so write it the way you
want the agent to read it — short, specific, actionable.

Add a file → segment appears in the UI. Delete it → it disappears. No
restart needed.
