import type { SectionConfigOverrides } from "./types";

const installation: SectionConfigOverrides = {
  base: {
    sectionDocs: "/configuration/installation",
    fieldOrder: ["ordinary_pc"],
    uiSchema: {
      ordinary_pc: {
        "ui:widget": "switch",
      },
    },
  },
};

export default installation;
