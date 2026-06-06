# services/acp — ACP (Agent Communication Protocol) client for Odysseus.
# Exposes the acp_call tool so Frank can send messages to external ACP agents
# (agents living in a different workspace/silo) and receive responses.
#
# The canonical use case: Frank cannot safely modify his own harness.
# He ACPs out to Mom (Claude Code, port 8001), who operates outside the
# harness and can make the changes safely.
