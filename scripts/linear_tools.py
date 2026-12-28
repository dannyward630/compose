"""python3 scripts/linear_tools.py <file>: sign in to Linear in the browser once, write the list of tools of its server for agents to
<file> as JSON, and end the sign-in again (linear_once). It calls no tool."""
import sys
import linear_once

ALLOWED = ("initialize", "notifications/initialized", "tools/list")
KEYS = ("name", "title", "description", "inputSchema", "outputSchema", "annotations")
WHOLE = ("no cursor", "a null cursor")  # how a list ends that nothing is missing from


class Tools(linear_once.Job):
    opening = ("Your browser will open to sign in to Linear. Linear will ask for reading and writing; allow both. "
               "This only reads the names and descriptions of Linear's tools, and signs out again.")
    closing = "Look through the file before you share it: descriptions can name teams or people."

    def __init__(self):
        super().__init__()
        self.out = {"complete": False, "form": None, "failed": None, "tools": [], "server": {}}
        self.dropped = set()

    def allowed(self, method, params):
        return method in ALLOWED

    def take(self, page, form):
        self.out["form"] = form
        self.out["tools"] += [{k: t[k] for k in KEYS if k in t} for t in page["tools"]]
        self.dropped.update(k for t in page["tools"] for k in t if k not in KEYS)
        self.out["server"].update(dropped_tool_keys=sorted(self.dropped), list_end=self.server.end)

    def ended(self):
        """The list is whole, once its last page was taken, when it ended as one does."""
        import fc_linearmcp
        if self.server.end not in WHOLE:
            raise fc_linearmcp.Trouble("", self.server.end)
        self.out["complete"] = self.whole = True

    def read(self):
        """With the older form, then one try of the newest, which gives the list when the older did not."""
        import fc_linearmcp, fc_signin
        server, out, about = self.server, self.out, self.out["server"]
        try:
            try:
                server.start()
                for page in server.pages():
                    self.take(page, server.said["protocolVersion"])
                self.ended()
            finally:
                said = server.said
                info, able = (said.get(k) if isinstance(said.get(k), dict) else {} for k in ("serverInfo", "capabilities"))
                about.update(protocol=fc_signin.plain(said.get("protocolVersion")), name=fc_signin.plain(info.get("name")), version=fc_signin.plain(info.get("version")),
                             capabilities=sorted(able), session="Mcp-Session-Id" in server.agreed, instructions_length=len(str(said.get("instructions") or "")))
                server.close()
        except Exception as e:  # noqa: BLE001  the file says it
            out["failed"] = server.fault(e)

        newest = about["newest"] = {"taken": False}
        older = out["form"]
        try:
            for page in server.pages(*fc_linearmcp.newest("tools/list", {})):
                if not newest["taken"]:  # resultType is what only a server of that form answers with
                    newest.update(taken=True, status=server.notes[-1]["status"], code=None, resultType=page.get("resultType") == "complete",
                                  ttlMs=page.get("ttlMs") if isinstance(page.get("ttlMs"), (int, float)) else None, cacheScope=fc_signin.plain(page.get("cacheScope")))
                if older:
                    break
                self.take(page, fc_linearmcp.NEWEST)
            else:
                self.ended()
        except Exception as e:  # noqa: BLE001
            newest.update({"failed": server.fault(e)} if newest["taken"] else server.fault(e))

    def text(self):
        self.out["server"]["requests"] = self.server.notes if self.server else []
        return super().text()

    def said(self, target):
        out = self.out
        failed = not self.whole and out["server"].get("newest", {}).get("failed") or out["failed"]
        how = failed and f"{failed['method'] or 'the start'} failed ({failed['reason']}" + (f", HTTP status {failed['status']})" if failed.get("status") else ")")
        return f"Wrote {len(out['tools'])} tools to {target}." + ("" if not failed else f" The list is whole, but {how}." if self.whole else f" The list is not complete: {how}.")


def main(argv):
    if len(argv) != 1:
        sys.exit("Name the file to write: python3 scripts/linear_tools.py <file>")
    linear_once.main(argv[0], Tools())


if __name__ == "__main__":
    main(sys.argv[1:])
