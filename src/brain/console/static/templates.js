// The settings the form proposes for each connector type, and one hint. Hosts are reserved example
// names. Pure.

const TEMPLATES = new Map([
  ["github", {
    api_url: "https://github.example.org/api/v3",
    token_ref: "console:token",
    anonymous_public: false,
    organisations: [{ login: "example-org", id: 1 }],
  }],
  ["web", {
    seeds: [{ url: "https://docs.example.org/" }],
  }],
  ["files", {
    backend: "local",
    root: "/srv/example-share",
    base_url: "https://files.example.org/share/",
  }],
  ["confluence", {
    base_url: "https://wiki.example.org",
    token_ref: "console:token",
    spaces: [{ key: "EXAMPLE" }],
  }],
  ["jira", {
    base_url: "https://issues.example.org",
    token_ref: "console:token",
    projects: [{ key: "EXAMPLE" }],
  }],
  ["confluencecloud", {
    base_url: "https://site.example.org",
    account: "bot@example.org",
    token_ref: "console:token",
    spaces: [{ key: "EXAMPLE" }],
  }],
  ["jiracloud", {
    base_url: "https://site.example.org",
    account: "bot@example.org",
    token_ref: "console:token",
    projects: [{ key: "EXAMPLE" }],
  }],
]);
const HINTS = new Map([
  ["github", "For github.com the host of api_url is api.github.com, without a path. "
    + "Each organisation needs its numeric id."],
  ["files", "root is a directory that this deployment allows as a local root."],
  ["confluence", "Content of a Confluence before 9.1 is visible to nobody. One without access "
    + "tokens (before 7.9) takes username and password_ref in place of token_ref, over https only. "
    + "Write console:password to enter the password here."],
  ["jira", "A Jira without access tokens (before 8.14) takes username and password_ref in place "
    + "of token_ref, over https only. Write console:password to enter the password here."],
  ["confluencecloud", "A Confluence in Atlassian Cloud; a self-hosted Confluence is the type "
    + "confluence. account is the account that the token belongs to. A token with scopes needs "
    + "api_base_url, the address of Atlassian's gateway: the token is then sent there, and "
    + "base_url, the site without /wiki, is only the link."],
  ["jiracloud", "A Jira in Atlassian Cloud; a self-hosted Jira is the type jira. account is the "
    + "account that the token belongs to. A token with scopes needs api_base_url, the address of "
    + "Atlassian's gateway: the token is then sent there, and base_url is only the link."],
]);

/** The template of `type` as text; an empty object for a type the page does not know. */
export const template = (type) => JSON.stringify(TEMPLATES.get(type) ?? {}, null, 2);
export const hint = (type) => HINTS.get(type) ?? "";
