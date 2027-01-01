"""Live decisions for the shared R11 acceptance scenarios."""
from tests.r11_common import FlashCase
from tests.r11_workflows import AcceptanceCases
from orbit.agent import PythonAgent


class ProjectMember(PythonAgent):
    def tools(self, observations):
        stages = {"Pico":["run_tests"],"Byte":["read_file","edit_file"]}.get(self.name,[])
        return stages[len(observations):len(observations)+1]

    def decide(self,system,history,observations,credentials):
        latest = history[-1]
        if self.required_tools and latest["sender"] == "Pico":
            # A failed acceptance supersedes the original implementation request.
            # Keep the complete timeline in SQLite, but send only the repair order.
            history = [latest]
        if self.name=="Atlas":
            rule = "只执行最后一条调度指令，按指定收件人发送一条消息。"
        elif self.name=="Pico":
            if "独立问候" in latest["text"]:
                rule = "这是独立问候任务。直接向林一问好，不用工具。"
            elif not observations:
                rule = "必须先调用 run_tests 实际测试一次，只有 type 和 name 两个字段。"
            else:
                report = observations[-1]
                rule = ("退出码 0，向林一报告通过。" if report.get("exit_code")==0
                        else "退出码非零，必须交给 Byte 修复到 seconds = 60，要求修复后再交 Pico。")
                rule += "正文须原样包含本次 revision 值 "+report["revision"]+"。"
        elif not observations:
            rule = "只调用无参数 read_file，只有 type 和 name 两个字段。"
        elif len(observations)==1:
            src = observations[0]["content"].strip()
            rule = f"当前原文为「{src}」。根据最后一条消息，只用一次 edit_file 将此行整体替换为指定代码。"
            if self.required_tools:
                rule += "old 必须与本次读取的整行原文完全一致，new 写修改后的新行，不能原样返回。"
            if src=="seconds = 61":
                rule += "修复版本必须保留标记，整行改成「seconds = 60  # repaired」。"
        elif "无需送验" in latest["text"]:
            rule = "成功后只回复林一已修改，不要交给他人。"
        else:
            rule = "修改成功后只向 Pico 发消息请求实际测试，正文必须带上本次 revision 值 "+observations[-1]["revision"]+"。"
        return super().decide(system+"\n严格执行本轮步骤。"+rule,history,observations,credentials)


class AcceptanceScenarios(AcceptanceCases, FlashCase):
    member = ProjectMember
