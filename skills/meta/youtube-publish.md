# YouTube Publish

## When to Use

The user wants the finished video on YouTube, and you are in a pipeline's `publish` stage. Uploading is optional: the stage is complete with an exported package when the user prefers to upload it themselves.

An upload is visible outside this machine and can't be fully taken back. **Never upload on an earlier or general "go ahead".**

## Process

1. **Prepare metadata** with the pipeline's publish director as usual (title, description, tags, chapters, thumbnail).
2. **Check availability.** If `youtube_publish` is unavailable, relay its `install_instructions` and offer the exported package instead. The user runs `scripts/youtube_auth.py` themselves: it needs their browser and asks for a secret. Never ask for a secret in chat.
3. **Ask for the two declarations.** Both are required and are the channel owner's to make:
   - `made_for_kids`: is the video directed at children?
   - `contains_synthetic_media`: does it show *realistic* altered or AI-generated content (a real person saying something they didn't, altered real footage, or a realistic scene that never happened)? Say which shots you think qualify and what you recommend.
4. **Preview** with `dry_run: true`. It checks YouTube's limits and returns exactly what would be sent.
5. **Stop at the publish gate.** Write the checkpoint as `awaiting_human` and show the video, title, full description, thumbnail, both declarations, and **visibility**. Recommend `private` first, so the user can check the processed video on YouTube before changing it there. Then end your turn.
6. **Upload once** after the user approves those settings. If they change any, show the new preview first. `public` needs the user to have said public.
7. **Record the result.** Add the returned entry to the stage's `publish_log` and keep any `exported` entry. Give the user the URL and every item in `warnings`.

## If It Fails

- The tool already resumes interrupted uploads. Don't call it again automatically.
- If the error mentions YouTube Studio, the video may already be there. Ask the user to check before any retry.
- `success: true` with warnings means the video **is** uploaded. Fix a missing thumbnail in YouTube Studio; re-uploading creates a duplicate.

## Limits

Caption tracks, playlists, and scheduled publishing are not supported. Point the user to YouTube Studio, and to the exported subtitle file if there is one. YouTube may ignore a custom thumbnail on a Short until it has finished processing.
