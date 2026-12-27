from feiyu.sdk import Arguments, Plugin, command, tool


class GreetingArgs(Arguments):
    name: str


class Entry(Plugin):
    def greet(self, name):
        return f"{self.ctx.config.get('prefix', '你好')}，{name}！"

    @command("hello", aliases=["问候"])
    async def hello(self, event):
        event.reply(self.greet(event.args or event.message.sender_id))

    @tool("greet_user", "按昵称生成问候语", GreetingArgs, retry_safe=True)
    async def greet_user(self, args):
        return self.greet(args.name)
