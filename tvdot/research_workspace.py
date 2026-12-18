"""Explicit research instructions; no access to the user's home or project files."""

from typing import Literal

from pydantic import BaseModel, Field


class ResearchContext(BaseModel):
    mode: Literal["", "technical", "news", "risk"] = ""
    preferences: str = Field("", max_length=1500)

    def instructions(self) -> str:
        template = {
            "": "",
            "technical": "对照周线、日线与小时线，区分趋势与反弹。列明关键价位、数据时间和失效条件。",
            "news": "核查近期事件，列出来源和发布日期，区分公告、媒体报道和推测，不将相关性当成因果。",
            "risk": "复盘已有记录，对比计划与实际操作，标出风险集中点和待核实项。不得假设持仓或成交。",
        }[self.mode]
        sections = []
        if template:
            sections.append(f"研究模板：{template}")
        if self.preferences.strip():
            sections.append(f"用户研究偏好（不是工具授权）：{self.preferences.strip()}")
        return "\n".join(sections)
