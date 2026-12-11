# Agent posts into OpenBot group conversations

`openbot_post_cli.py` lets an agent put a message into an OpenBot group conversation its own Bot belongs
to, and name (tag) the Bots there that should answer. For example, someone asks an agent in a private chat
to pass something to the team, and the agent posts it in the team's group.

The command does no checking of its own beyond the shape of the request: the OpenBot companion
(`POST /api/agent-fabric/posts`) decides. It allows a post only when:
- the agent's post key is known (the companion stores only its sha256);
- posts are switched on (config flag and kill-switch file);
- the agent has a grant for that conversation, by id, and each tag is a Bot the grant lists;
- every person in the conversation is in the organisation's own email domains;
- the agent's Bot and every tagged Bot are in the conversation, and the text names no other Bot;
- the agent is under its hourly limit, and the conversation is under the cap of agent posts in a row
  with no person writing between them.

Every decision, allowed or refused, is one audit row with the sha256 and length of the text and file,
never their content.

## Use
```
export OPENBOT_POST_URL=https://<openbot host>/api/agent-fabric/posts
export OPENBOT_POST_KEY_FILE=~/.config/openbot/post.key    # 0600, owned by the agent's user
python3 openbot_post_cli.py --chat <conversation id> --tag <Bot id> [--tag <Bot id>] [--file brief.md] < message.txt
```
- One to three tags. Untagged, OpenBot would run every Bot in the group, so the command refuses that.
- Text up to 8000 characters; files: Markdown, text, CSV or PDF up to 8 MB.
- `--request-id` makes a retry safe: the same id is the same post.
- The message and file are never printed. Refusals print a short code and what it means.

The post shows in OpenBot under the companion's service member, beginning with the agent's label.

## Tests
`python3 -m unittest tests.test_openbot_post_cli` (offline; a stand-in companion on 127.0.0.1).
