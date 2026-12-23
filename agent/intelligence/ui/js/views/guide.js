// Help › Access guide: signing in, projects and roles for everyone, and setting them up for administrators.
// The role table is read from the platform (Administration › Roles), so it shows the roles as they are.

import { api, esc, table, access } from "../ui.js";

export async function accessGuide(root) {
  let roles = null;
  try { roles = await api("/api/roles"); } catch (e) { /* signed out or sign-in off without roles: the text alone */ }
  const u = access.user;
  root.innerHTML = `
    <div class="card"><h2>Signing in</h2><ul>
      <li>Every person signs in with their own name and password. A new account, or one whose password an administrator reset, chooses its own password at the first sign-in.</li>
      <li>Change your password at any time from the menu with your name (top right); Sign out is there too.</li>
      <li>Ten wrong passwords lock a name for five minutes. A session ends after the signed-in time, or sooner when it is idle (Platform settings › Sign-in).</li>
      <li>Until the first administrator exists the platform is open on this machine and every action is recorded as “local”.</li></ul></div>
    <div class="card"><h2>Projects</h2><ul>
      <li>A project is a workspace: its applications, its frameworks (and main framework), its scenario folder and its own settings.</li>
      <li>You see only the projects you are a member of. With more than one, choose it at the top right: every screen then shows that project only.</li>
      <li>A link to something of another project shows “not in project”: ask an administrator to add you, or to add the application or framework to your project.</li>
      <li>Every job, run and change records who did it and in which project (Administration › Audit log).</li></ul></div>
    <div class="card"><h2>Roles</h2>
      <p>You hold one role in each of your projects. A role is a set of permissions, one per functionality; menus and buttons your role does not allow are hidden or greyed out, with the permission named on the button.</p>
      ${roles ? table([{ label: "Role", html: (r) => `<b>${esc(r.name)}</b>${r.builtin ? "" : ' <span class="badge">custom</span>'}` },
                       { label: "What it is for", value: (r) => r.description || "" },
                       { label: "Permissions", value: (r) => `${r.permissions.length} of ${roles.permissions.length}` }], roles.roles) : ""}
      ${u ? `<p class="small">You: ${esc(u.name)}${u.role_name ? `, ${esc(u.role_name)} in ${esc(u.project_name || "")}` : ""}${u.platform_admin ? " · platform administrator" : ""}.</p>` : ""}</div>
    <div class="card"><h2>For platform administrators</h2><ol>
      <li><b>Turn sign-in on</b>: Administration › Users › Create the first administrator.</li>
      <li><b>Make a project</b>: Administration › Projects › New project. Then, on its tabs: Applications, Frameworks (and the main framework builds publish into), Scenario folder (a folder with frameworks.json and Scenarios/), Settings (only what differs from the platform).</li>
      <li><b>Add people</b>: Administration › Users › Add a user with a temporary password, a project and a role; “Projects…” changes a person's role in each project. Disable rather than delete when someone leaves: their history stays.</li>
      <li><b>Shape roles</b>: Administration › Roles. Ready-made roles are fixed; start a custom role from one of them and tick what it allows. Changes apply at once.</li>
      <li><b>Hand a project over</b>: give someone the Project admin role in it. They then manage its members and settings (Administration › Project settings), not other projects nor the platform.</li>
      <li><b>Review</b>: Administration › Audit log, filtered by project, person and action. Archive a project that is finished: its data is kept and it can be restored.</li></ol></div>
    <div class="card"><h2>For project administrators</h2><ul>
      <li>Administration › Project settings: add members and set their roles, and set the project's own values (defaults, triage, flakiness, reports, keyword catalog, Scenario Builder options).</li>
      <li>Applications, frameworks, the scenario folder and new accounts are a platform administrator's.</li></ul></div>`;
}
