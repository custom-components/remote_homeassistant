"""Whether a user of this instance may act on the remote: the link's token must not lend them its rights."""
from functools import partial

from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.exceptions import Unauthorized, UnknownUser


def _admin_only(hass, domain, service):
    """Whether Home Assistant keeps this action for administrators."""
    # shortcut: only what this instance has can be looked up, a proxy action of an integration it lacks is not known
    # to be reserved. A link with a token that is not an administrator's lets the remote refuse it.
    if domain == "hassio" or service == "reload":
        return True
    registered = hass.services.async_services_for_domain(domain).get(service)
    target = registered and registered.job.target
    # Not public, read from the way helpers/service.py registers them; test_hardening.py fails if that changes.
    return isinstance(target, partial) and (
        getattr(target.func, "__name__", "") == "_async_admin_handler" or bool(target.keywords.get("admin_only"))
    )


async def async_check_user(hass, context, domain, service, entity_ids=None):
    """Raise as Home Assistant does when the user behind an action may not run it; automations have no user.

    Without entity IDs, as for a proxy action, the user must be allowed to control every entity.
    """
    if not context.user_id:
        return
    user = await hass.auth.async_get_user(context.user_id)
    if user is None:
        raise UnknownUser(context=context)
    if user.is_admin:
        return
    if entity_ids is None:
        allowed = user.permissions.access_all_entities(POLICY_CONTROL)
    else:
        allowed = all(user.permissions.check_entity(entity_id, POLICY_CONTROL) for entity_id in entity_ids)
    if not allowed or _admin_only(hass, domain, service):
        raise Unauthorized(context=context, permission=POLICY_CONTROL)
