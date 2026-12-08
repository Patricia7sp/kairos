import { request } from "./api.js";

const modelsPath = "/api/protected/models";

export const protectedModelsApi = {
  list: ({ refresh = true, signal } = {}) =>
    request(refresh ? modelsPath : `${modelsPath}?refresh=false`, { cookieOnly: true, signal }),
  select: (model, { signal } = {}) =>
    request(modelsPath, { method: "POST", body: model, cookieOnly: true, signal }),
};
