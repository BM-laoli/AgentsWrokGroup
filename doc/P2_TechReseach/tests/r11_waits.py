"""Live decisions for the shared R11 wait scenarios."""
from tests.r11_common import FlashCase
from tests.r11_workflows import WaitCases
from orbit.agent import PythonAgent


class WaitingMember(PythonAgent):
    def decide(self,system,history,observations,credentials):
        if self.name=="Atlas":
            if history[-1]["sender"]=="林一":
                step = "只给 Byte 发一条委派，要求在已有方案的末尾新增接口说明，并回信给 Atlas。"
            elif not observations:
                step = "必须用一次 read_file 读取子任务提交后的完整方案。"
            else:
                step = "向林一报告刚读取的方案和接口名称。"
        elif self.identity=="Nova":
            step = ("先使用 read_file 读取默认文件。" if not observations else
                    "把读到的接口名称直接发给 Byte。")
        elif "独立任务" in history[-1]["text"]:
            step = "直接给林一发送一句简短问候，不使用工具。"
        elif self.role=="接口咨询":
            step = ("只向 Nova 询问 timer.py 里的接口名称，不使用工具。" if history[-1]["sender"]=="林一"
                    else "将 Nova 的回答转发给林一，不再调用工具。")
        elif not observations:
            step = "用一次无参数 read_file 读取已有方案。"
        elif len(observations)==1:
            step = "用 edit_file 将唯一的【待补】替换为【接口 start_timer】。不附路径。"
        else:
            step = "修改成功后只给 Atlas 发送回信，告知已更新，请其重读。"
        return super().decide(system+"\n本轮严格按此步骤执行。"+step,history,observations,credentials)


class WaitScenarios(WaitCases, FlashCase):
    member = WaitingMember
    agenda_member = PythonAgent
