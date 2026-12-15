"""Opt-in live test, uses the existing DeepSeek credentials (six prompts)."""
import asyncio
import tempfile
import uuid
from collaboration.workspace import WorkspaceManager
from collaboration.team_sessions import TeamSessions

async def main():
    with tempfile.TemporaryDirectory() as root:
        workspace = WorkspaceManager(root).create('live team test')
        async with TeamSessions(workspace) as team:
            tokens = {a.id: 'AH-' + uuid.uuid4().hex for a in workspace.agents}
            for agent, token in tokens.items():
                result = await team.prompt(agent, f'记住代号 {token}。不要使用工具或写文件，只回复 OK。')
                assert result.success, result.error
            before = {s['agent_id']: s['pid'] for s in team.snapshot()}
            assert None not in before.values() and len(set(before.values())) == 3, before
            for agent, token in tokens.items():
                result = await team.prompt(agent, '只返回本会话上一轮记住的代号，不使用工具。')
                assert result.success, result.error
                assert token in result.output, result.output
                assert all(other not in result.output for key, other in tokens.items() if key != agent)
            after = {s['agent_id']: s['pid'] for s in team.snapshot()}
            assert before == after, (before, after)
            print('PASS: three independent Pi processes, context reuse:', after)
        assert all(s['pid'] is None for s in team.snapshot())
        print('PASS: all sessions closed')

if __name__ == '__main__':
    asyncio.run(main())
