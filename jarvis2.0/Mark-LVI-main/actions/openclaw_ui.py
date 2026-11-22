"""OpenCLAW is no longer a JARVIS tool.

Clicks and field writes go through actions/agent_desktop.py. This module
stays so an old import path does not crash, and it exposes no TOOL, so the
action loader does not offer it to the model.
"""
