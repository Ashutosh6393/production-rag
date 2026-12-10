from uuid import UUID

import streamlit as st

from frontend.api import APIError


def list_members(client, workspace):
    members, after, seen = [], None, set()
    while True:
        params = {"after": after} if after else {}
        page = client.request("GET", f"/workspaces/{workspace}/members", workspace=workspace, params=params)
        members.extend(page["members"])
        after = page["next_after"]
        if not after:
            return members
        if after in seen:
            raise APIError("Could not load all members.", 500)
        seen.add(after)


def show_workspace_admin(client, workspace, current_user_id, members, workspace_name):
    if st.session_state.get("member_scope") != workspace:
        st.session_state.member_scope = workspace
        st.session_state.member_after = None
        st.session_state.member_notice = None
        st.session_state.workspace_name = workspace_name
        st.session_state.workspace_notice = None
    with st.sidebar.expander("Workspace settings"):
        if st.session_state.get("workspace_notice"):
            st.success(st.session_state.pop("workspace_notice"))
        with st.form("workspace_form"):
            name = st.text_input("Workspace name", key="workspace_name", max_chars=200)
            save = st.form_submit_button("Save workspace name", key="save_workspace_name")
        if save:
            if not name.strip():
                st.error("Enter a workspace name.")
            else:
                try:
                    client.request("PATCH", f"/workspaces/{workspace}", workspace=workspace,
                                   json={"name": name.strip()})
                    st.session_state.workspace_notice = "Workspace name updated."
                    st.rerun()
                except APIError as error:
                    st.error(str(error))
    with st.sidebar.expander("Manage people"):
        if st.session_state.get("member_notice"):
            st.success(st.session_state.pop("member_notice"))
        with st.form("invite_form", clear_on_submit=True):
            email = st.text_input("Email address", key="invite_email")
            role = st.selectbox("Invitation role", ["MEMBER", "ADMIN"])
            create = st.form_submit_button("Create invitation", key="create_invitation")
        if create:
            try:
                with st.spinner("Creating invitation..."):
                    result = client.request("POST", f"/workspaces/{workspace}/invitations", workspace=workspace,
                                            json={"email": email.strip(), "role": role})
                st.write("Share this code privately. It will only be shown now.")
                st.code(result["secret"])
                st.write("Invitation ID: " + result["invitation_id"])
                st.write("Expires: " + result["expires_at"])
            except APIError as error:
                st.error(str(error))
        with st.form("revoke_form", clear_on_submit=True):
            invitation_id = st.text_input("Invitation ID to cancel")
            revoke = st.form_submit_button("Cancel invitation")
        if revoke:
            try:
                invite_id = str(UUID(invitation_id))
                client.request("DELETE", f"/workspaces/{workspace}/invitations/{invite_id}", workspace=workspace)
                st.success("Invitation cancelled.")
            except ValueError:
                st.error("Enter a valid invitation ID.")
            except APIError as error:
                st.error(str(error))
    with st.sidebar.expander("Members"):
        try:
            others = [m for m in members if m["user_id"] != current_user_id]
            if others:
                choices = {m["user_id"]: m.get("email") or m.get("display_name") or m["user_id"] for m in others}
                person = st.selectbox("Member", list(choices), format_func=choices.get)
                member = next(m for m in others if m["user_id"] == person)
                new_role = st.selectbox("Member role", ["MEMBER", "ADMIN"],
                                        index=0 if member["role"] == "MEMBER" else 1)
                if st.button("Save member role"):
                    client.request("PATCH", f"/workspaces/{workspace}/members/{person}", workspace=workspace,
                                   json={"role": new_role, "is_active": True})
                    st.session_state.member_notice = "Member updated."
                    st.rerun()
                if st.button("Remove member", type="primary"):
                    client.request("PATCH", f"/workspaces/{workspace}/members/{person}", workspace=workspace,
                                   json={"role": member["role"], "is_active": False})
                    st.session_state.member_notice = "Member removed."
                    st.rerun()
            else:
                st.caption("No other members yet.")
        except APIError as error:
            st.error(str(error))


def show_document_access(client, workspace, document, members, current_user_id):
    try:
        scope = (workspace, document)
        if st.session_state.get("access_scope") != scope:
            st.session_state.access_scope = scope
            st.session_state.access_after = None
            st.session_state.access_notice = None
        if st.session_state.get("access_notice"):
            st.success(st.session_state.pop("access_notice"))
        params = {"after": st.session_state.access_after} if st.session_state.access_after else {}
        page = client.request("GET", f"/documents/{document}/access", workspace=workspace, params=params)
        st.write("People with access")
        emails = {member["user_id"]: member.get("email") for member in members}
        for grant in page["grants"]:
            email = emails.get(grant["user_id"])
            if not email and grant["user_id"] == current_user_id:
                email = st.user.get("email")
            st.text(f"{email or 'Email unavailable'}: {grant['permission']}")
        if page["next_after"] and st.button("Next access page"):
            st.session_state.access_after = page["next_after"]
            st.rerun()
        if st.session_state.access_after and st.button("First access page"):
            st.session_state.access_after = None
            st.rerun()
        choices = {m["user_id"]: m.get("email") or m.get("display_name") or m["user_id"]
                   for m in members if m["user_id"] != current_user_id}
        if not choices:
            st.info("There are no other members to share with.")
            return
        with st.form("access_form", clear_on_submit=True):
            user_id = st.selectbox("Member email", list(choices), format_func=choices.get, key="access_user")
            permission = st.selectbox("Permission", ["READ", "WRITE", "ADMIN"])
            grant = st.form_submit_button("Save access", key="grant_access")
            remove = st.form_submit_button("Remove access", type="primary")
        if grant or remove:
            target = str(UUID(user_id))
            path = f"/documents/{document}/access/{target}"
            if grant:
                client.request("PUT", path, workspace=workspace, json={"permission": permission})
            else:
                client.request("DELETE", path, workspace=workspace)
            st.session_state.access_notice = "Document access updated."
            st.rerun()
    except ValueError:
        st.error("Enter a valid user ID.")
    except APIError as error:
        st.error(str(error))
