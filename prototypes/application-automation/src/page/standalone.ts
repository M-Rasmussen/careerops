// The page code without the extension, for another executor (used by the Playwright comparison).
import { Form } from "./fields";
import { PLATFORMS } from "./platforms";

Object.assign(globalThis, { form: (platform: string) => new Form(PLATFORMS[platform]!) });
