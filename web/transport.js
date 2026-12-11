export async function api(path, method = "GET", data) {
  const options = {method};
  if (data !== undefined) {
    options.headers = {"Content-Type": "application/json"};
    options.body = JSON.stringify(data);
  }
  const response = await fetch(`/gridshade/v1/${path}`, options);
  const result = await response.json();
  if (!response.ok) throw Object.assign(new Error(result.message ?? "请求失败"), {code: result.code, details: result});
  return result;
}

export const element = id => document.getElementById(id);
