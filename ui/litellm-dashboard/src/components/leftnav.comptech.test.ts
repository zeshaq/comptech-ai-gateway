import { describe, expect, it } from "vitest";
import { visibleMenuGroups, type MenuGroup } from "./leftnav";

describe("leftnav (Comptech offline)", () => {
  it("drops Lens, Learning Resources and any external entry", () => {
    const groups: MenuGroup[] = [
      {
        groupLabel: "X",
        items: [
          { key: "lens", page: "lens", label: "Lens" },
          { key: "learning-resources", page: "learning-resources", label: "LR", external_url: "https://x.y" },
          { key: "ext", page: "ext", label: "Ext", external_url: "https://x.y" },
          { key: "keys", page: "keys", label: "Keys" },
        ],
      },
    ];
    const out = visibleMenuGroups(groups, { userRole: "Admin", isViewOnly: false, isOrgAdmin: false, isTeamAdmin: false });
    expect(out[0].items.map((i) => i.key)).toEqual(["keys"]);
  });
});
