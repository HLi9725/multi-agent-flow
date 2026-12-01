import os
import pytest
import threading
from dataclasses import replace

from scripts._lib.core.agent_schema import CapabilitySupport, HostCapabilities
from scripts._lib.core.adapter_manifest import (
    AdapterManifest,
    AuthBoundaryType,
    BillingBoundaryType,
    ExecutionMode,
    HostSurface,
    PlatformVerification,
    VerificationLevel,
)
from scripts._lib.core.adapter_registry import (
    AdapterRegistry,
    AdapterRegistryError,
    AdapterResolutionDecision,
    AdapterResolutionRequest,
    ResolutionStatus,
)
from scripts._lib.core.adapter_conformance import (
    StandardTestFakeAdapter,
    create_standard_fake_manifest,
)


def test_registry_registration_and_get():
    registry = AdapterRegistry(context_id="ctx_1")
    adapter = StandardTestFakeAdapter(adapter_id="fake_1")
    manifest = create_standard_fake_manifest("fake_1")

    registry.register(adapter, manifest)
    assert registry.get("fake_1") is adapter
    assert registry.get_manifest("fake_1") is manifest
    assert len(registry.list_manifests()) == 1

    # Duplicate registration rejected
    with pytest.raises(AdapterRegistryError, match="already registered"):
        registry.register(adapter, manifest)


def test_registry_adapter_id_mismatch_rejected():
    # DEF-T0049-4: Adapter implementation ID must match Manifest ID
    registry = AdapterRegistry(context_id="ctx_id_check")
    adapter = StandardTestFakeAdapter(adapter_id="adapter_impl_id")
    manifest = create_standard_fake_manifest("manifest_id_differs")

    with pytest.raises(AdapterRegistryError, match="does not match Manifest adapter_id"):
        registry.register(adapter, manifest)

    # Ensure no partial state remained
    assert registry.get("manifest_id_differs") is None
    assert len(registry.list_manifests()) == 0


def test_registry_fake_adapter_cannot_claim_verified_top_or_platform():
    # DEF-T0049-8: Fake adapter (is_real_host=False) cannot have top-level OR platform-level verified
    registry = AdapterRegistry(context_id="ctx_fake_ver")
    adapter = StandardTestFakeAdapter(adapter_id="fake_ver_adp")

    pv_win_verified = PlatformVerification(
        operating_system="windows",
        host_surface=HostSurface.NATIVE,
        verification_level=VerificationLevel.NATIVE_VERIFIED,
        verified_version="1.0.0",
        verified_at="2026-08-26T10:00:00Z",
        e2e_evidence_refs=("fake-e2e-ref",)
    )
    pv_mac_static = PlatformVerification(
        operating_system="macos",
        host_surface=HostSurface.NATIVE,
        verification_level=VerificationLevel.STATIC_ONLY,
        verified_version="1.0.0"
    )

    # Manifest with top-level STATIC_ONLY, but Windows platform is NATIVE_VERIFIED
    manifest = AdapterManifest(
        schema_version="2.0",
        adapter_id="fake_ver_adp",
        display_name="Fake Claiming Platform Verified",
        implementation_version="1.0.0",
        host_surface=HostSurface.NATIVE,
        verification_level=VerificationLevel.STATIC_ONLY,
        capabilities={},
        workspace_modes=("isolated",),
        identity_fields=("id",),
        auth_boundary=AuthBoundaryType.NONE,
        billing_boundary=BillingBoundaryType.UNMETERED,
        platform_version_constraint=">=1.0.0",
        supported_operating_systems=("windows", "macos"),
        platform_verifications={"windows": pv_win_verified, "macos": pv_mac_static},
        executable_candidates_by_os={"windows": (), "macos": ()},
        config_path_templates_by_os={"windows": (), "macos": ()},
        conformance_suite_version="2.0"
    )

    # Registering fake adapter with platform-level verified must be REJECTED!
    with pytest.raises(AdapterRegistryError, match="is_real_host=False"):
        registry.register(adapter, manifest)


def test_registry_context_and_project_id_binding():
    # DEF-T0049-5: Registry context_id bound to request.project_id
    reg_a = AdapterRegistry(context_id="project_A")
    reg_b = AdapterRegistry(context_id="project_B")

    adp_a = StandardTestFakeAdapter(adapter_id="adp_a")
    man_a = create_standard_fake_manifest("adp_a")
    reg_a.register(adp_a, man_a)

    assert reg_a.get("adp_a") is not None
    assert reg_b.get("adp_a") is None

    # Request matching project_A succeeds
    req_match = AdapterResolutionRequest(
        project_id="project_A",
        allowed_verification_levels=(VerificationLevel.STATIC_ONLY,)
    )
    assert reg_a.resolve(req_match).decision_status == ResolutionStatus.SELECTED

    # Request with mismatched project_B on reg_a fails-closed
    req_mismatch = AdapterResolutionRequest(
        project_id="project_B",
        allowed_verification_levels=(VerificationLevel.STATIC_ONLY,)
    )
    d_mismatch = reg_a.resolve(req_mismatch)
    assert d_mismatch.decision_status == ResolutionStatus.UNSUPPORTED
    assert "Project ID mismatch" in d_mismatch.reason


def test_registry_verification_level_fail_closed_and_empty_set():
    # DEF-T0049-1: Empty allowed_verification_levels must raise ValueError
    with pytest.raises(ValueError, match="non-empty tuple of VerificationLevel"):
        AdapterResolutionRequest(
            project_id="p1",
            allowed_verification_levels=()  # Empty!
        )


def test_registry_unsupported_level_never_selected():
    # DEF-T0049-1: UNSUPPORTED verification level can NEVER be selected
    registry = AdapterRegistry(context_id="p1")

    pv_win = PlatformVerification(
        operating_system="windows",
        host_surface=HostSurface.SIMULATED,
        verification_level=VerificationLevel.UNSUPPORTED,
        verified_version="1.0.0"
    )
    man = AdapterManifest(
        schema_version="2.0",
        adapter_id="unsupported_adp",
        display_name="Unsupported",
        implementation_version="1.0.0",
        host_surface=HostSurface.SIMULATED,
        verification_level=VerificationLevel.UNSUPPORTED,
        capabilities={},
        workspace_modes=("isolated",),
        identity_fields=("id",),
        auth_boundary=AuthBoundaryType.NONE,
        billing_boundary=BillingBoundaryType.UNMETERED,
        platform_version_constraint=">=1.0.0",
        supported_operating_systems=("windows",),
        platform_verifications={"windows": pv_win},
        executable_candidates_by_os={"windows": ()},
        config_path_templates_by_os={"windows": ()},
        conformance_suite_version="2.0"
    )
    adp = StandardTestFakeAdapter(adapter_id="unsupported_adp")
    registry.register(adp, man)

    # Even if allowed_verification_levels contains UNSUPPORTED, it must be rejected!
    req = AdapterResolutionRequest(
        target_os="windows",
        project_id="p1",
        allowed_verification_levels=(VerificationLevel.UNSUPPORTED, VerificationLevel.STATIC_ONLY)
    )
    decision = registry.resolve(req)
    assert decision.decision_status == ResolutionStatus.UNSUPPORTED
    assert "UNSUPPORTED can never be selected" in decision.reason


def test_registry_static_only_rejected_for_verified_automatic():
    # DEF-T0049-1: STATIC_ONLY cannot enter verified_automatic execution mode
    registry = AdapterRegistry(context_id="p1")
    adp = StandardTestFakeAdapter(adapter_id="static_adp")
    man = create_standard_fake_manifest("static_adp")
    registry.register(adp, man)

    req_auto = AdapterResolutionRequest(
        project_id="p1",
        execution_mode=ExecutionMode.VERIFIED_AUTOMATIC,
        allowed_verification_levels=(VerificationLevel.STATIC_ONLY,)
    )
    decision = registry.resolve(req_auto)
    assert decision.decision_status == ResolutionStatus.UNSUPPORTED
    assert "cannot be selected for verified_automatic" in decision.reason


def test_registry_ghost_capability_rejected():
    # DEF-T0049-2: Manifest claims ghost capability not present in HostCapabilities
    registry = AdapterRegistry(context_id="p1")

    pv_win = PlatformVerification(
        operating_system="windows",
        host_surface=HostSurface.SIMULATED,
        verification_level=VerificationLevel.STATIC_ONLY,
        verified_version="1.0.0"
    )
    man = AdapterManifest(
        schema_version="2.0",
        adapter_id="ghost_adp",
        display_name="Ghost Capability Adapter",
        implementation_version="1.0.0",
        host_surface=HostSurface.SIMULATED,
        verification_level=VerificationLevel.STATIC_ONLY,
        capabilities={"ghost_capability_x": "supported"},  # Ghost capability!
        workspace_modes=("isolated",),
        identity_fields=("id",),
        auth_boundary=AuthBoundaryType.NONE,
        billing_boundary=BillingBoundaryType.UNMETERED,
        platform_version_constraint=">=1.0.0",
        supported_operating_systems=("windows",),
        platform_verifications={"windows": pv_win},
        executable_candidates_by_os={"windows": ()},
        config_path_templates_by_os={"windows": ()},
        conformance_suite_version="2.0"
    )
    adp = StandardTestFakeAdapter(adapter_id="ghost_adp")
    registry.register(adp, man)

    # Resolution requesting ghost_capability_x must fail-closed
    req = AdapterResolutionRequest(
        project_id="p1",
        required_capabilities=("ghost_capability_x",),
        allowed_verification_levels=(VerificationLevel.STATIC_ONLY,)
    )
    decision = registry.resolve(req)
    assert decision.decision_status == ResolutionStatus.UNSUPPORTED
    assert "ghost_capability_x" in decision.missing_capabilities


def test_registry_exact_id_no_manual_fallback():
    # DEF-T0049-7: Exact adapter_id specified cannot use manual fallback
    registry = AdapterRegistry(context_id="p1")
    adp = StandardTestFakeAdapter(adapter_id="my_exact_adapter")
    man = create_standard_fake_manifest("my_exact_adapter")
    registry.register(adp, man)

    # Exact match missing with allow_manual_fallback=True -> must still be UNSUPPORTED!
    req_missing = AdapterResolutionRequest(
        project_id="p1",
        adapter_id="unregistered_adapter",
        allowed_verification_levels=(VerificationLevel.STATIC_ONLY,),
        allow_manual_fallback=True
    )
    decision_missing = registry.resolve(req_missing)
    assert decision_missing.decision_status == ResolutionStatus.UNSUPPORTED


def test_registry_selection_strategies():
    # DEF-T0049-10: Test deterministic, priority, and first_match strategies
    registry = AdapterRegistry(context_id="p_strat")

    # Create candidate A (priority=10) and candidate B (priority=50)
    adp_a = StandardTestFakeAdapter(adapter_id="adapter_a")
    pv_a = PlatformVerification(
        operating_system="windows",
        host_surface=HostSurface.SIMULATED,
        verification_level=VerificationLevel.STATIC_ONLY,
        verified_version="1.0.0"
    )
    man_a = AdapterManifest(
        schema_version="2.0",
        adapter_id="adapter_a",
        display_name="Adapter A",
        implementation_version="1.0.0",
        host_surface=HostSurface.SIMULATED,
        verification_level=VerificationLevel.STATIC_ONLY,
        capabilities={"worktree": "supported"},
        workspace_modes=("isolated",),
        identity_fields=("id",),
        auth_boundary=AuthBoundaryType.NONE,
        billing_boundary=BillingBoundaryType.UNMETERED,
        platform_version_constraint=">=1.0.0",
        supported_operating_systems=("windows",),
        platform_verifications={"windows": pv_a},
        executable_candidates_by_os={"windows": ()},
        config_path_templates_by_os={"windows": ()},
        conformance_suite_version="2.0",
        extra={"priority": 10}
    )

    adp_b = StandardTestFakeAdapter(adapter_id="adapter_b")
    pv_b = PlatformVerification(
        operating_system="windows",
        host_surface=HostSurface.SIMULATED,
        verification_level=VerificationLevel.STATIC_ONLY,
        verified_version="1.0.0"
    )
    man_b = AdapterManifest(
        schema_version="2.0",
        adapter_id="adapter_b",
        display_name="Adapter B",
        implementation_version="1.0.0",
        host_surface=HostSurface.SIMULATED,
        verification_level=VerificationLevel.STATIC_ONLY,
        capabilities={"worktree": "supported"},
        workspace_modes=("isolated",),
        identity_fields=("id",),
        auth_boundary=AuthBoundaryType.NONE,
        billing_boundary=BillingBoundaryType.UNMETERED,
        platform_version_constraint=">=1.0.0",
        supported_operating_systems=("windows",),
        platform_verifications={"windows": pv_b},
        executable_candidates_by_os={"windows": ()},
        config_path_templates_by_os={"windows": ()},
        conformance_suite_version="2.0",
        extra={"priority": 50}
    )

    registry.register(adp_a, man_a)
    registry.register(adp_b, man_b)

    # 1. Strategy: first_match -> picks adapter_a (first in sorted adapter_id)
    req_first = AdapterResolutionRequest(
        target_os="windows",
        project_id="p_strat",
        required_capabilities=("worktree",),
        allowed_verification_levels=(VerificationLevel.STATIC_ONLY,),
        selection_strategy="first_match"
    )
    d_first = registry.resolve(req_first)
    assert d_first.decision_status == ResolutionStatus.SELECTED
    assert d_first.selected_adapter_id == "adapter_a"

    # 2. Strategy: priority -> picks adapter_b (priority 50 > 10)
    req_prio = AdapterResolutionRequest(
        target_os="windows",
        project_id="p_strat",
        required_capabilities=("worktree",),
        allowed_verification_levels=(VerificationLevel.STATIC_ONLY,),
        selection_strategy="priority"
    )
    d_prio = registry.resolve(req_prio)
    assert d_prio.decision_status == ResolutionStatus.SELECTED
    assert d_prio.selected_adapter_id == "adapter_b"

    # 3. Strategy: deterministic has no implicit ranking policy -> fail closed as ambiguous
    req_det = AdapterResolutionRequest(
        target_os="windows",
        project_id="p_strat",
        required_capabilities=("worktree",),
        allowed_verification_levels=(VerificationLevel.STATIC_ONLY,),
        selection_strategy="deterministic"
    )
    d_det = registry.resolve(req_det)
    assert d_det.decision_status == ResolutionStatus.AMBIGUOUS
    assert d_det.selected_adapter_id is None


def test_registry_never_ranks_verification_levels_numerically():
    class RealHostAdapter(StandardTestFakeAdapter):
        def detect_capabilities(self):
            return HostCapabilities(is_real_host=True)

    registry = AdapterRegistry(context_id="p_no_level_rank")
    static_adapter = StandardTestFakeAdapter(adapter_id="static_high_priority")
    static_manifest = replace(
        create_standard_fake_manifest("static_high_priority"),
        extra={"priority": 100}
    )

    native_pv = PlatformVerification(
        operating_system="windows",
        host_surface=HostSurface.NATIVE,
        verification_level=VerificationLevel.NATIVE_VERIFIED,
        verified_version="1.0.0",
        verified_at="2026-08-26T10:00:00Z",
        e2e_evidence_refs=("e2e:native-low-priority",)
    )
    native_manifest = AdapterManifest(
        schema_version="2.0",
        adapter_id="native_low_priority",
        display_name="Native Low Priority",
        implementation_version="1.0.0",
        host_surface=HostSurface.NATIVE,
        verification_level=VerificationLevel.STATIC_ONLY,
        capabilities={},
        workspace_modes=("isolated",),
        identity_fields=("id",),
        auth_boundary=AuthBoundaryType.NONE,
        billing_boundary=BillingBoundaryType.UNMETERED,
        platform_version_constraint=">=1.0.0",
        supported_operating_systems=("windows",),
        platform_verifications={"windows": native_pv},
        executable_candidates_by_os={"windows": ()},
        config_path_templates_by_os={"windows": ()},
        conformance_suite_version="2.0",
        extra={"priority": 0}
    )
    registry.register(static_adapter, static_manifest)
    registry.register(RealHostAdapter("native_low_priority"), native_manifest)

    allowed_levels = (VerificationLevel.STATIC_ONLY, VerificationLevel.NATIVE_VERIFIED)
    priority_decision = registry.resolve(AdapterResolutionRequest(
        project_id="p_no_level_rank",
        target_os="windows",
        allowed_verification_levels=allowed_levels,
        selection_strategy="priority"
    ))
    assert priority_decision.decision_status == ResolutionStatus.SELECTED
    assert priority_decision.selected_adapter_id == "static_high_priority"

    deterministic_decision = registry.resolve(AdapterResolutionRequest(
        project_id="p_no_level_rank",
        target_os="windows",
        allowed_verification_levels=allowed_levels,
        selection_strategy="deterministic"
    ))
    assert deterministic_decision.decision_status == ResolutionStatus.AMBIGUOUS


def test_registry_auth_and_billing_boundaries():
    # DEF-T0049-11: Auth and Billing boundary filtering
    registry = AdapterRegistry(context_id="p_bound")

    adp_local = StandardTestFakeAdapter(adapter_id="adp_local")
    pv_local = PlatformVerification(
        operating_system="windows",
        host_surface=HostSurface.SIMULATED,
        verification_level=VerificationLevel.STATIC_ONLY,
        verified_version="1.0.0"
    )
    man_local = AdapterManifest(
        schema_version="2.0",
        adapter_id="adp_local",
        display_name="Local Adapter",
        implementation_version="1.0.0",
        host_surface=HostSurface.SIMULATED,
        verification_level=VerificationLevel.STATIC_ONLY,
        capabilities={},
        workspace_modes=("isolated",),
        identity_fields=("id",),
        auth_boundary=AuthBoundaryType.USER_LOCAL,
        billing_boundary=BillingBoundaryType.USER_SUBSCRIPTION,
        auth_context_id="account:local-a",
        billing_context_id="subscription:team-a",
        platform_version_constraint=">=1.0.0",
        supported_operating_systems=("windows",),
        platform_verifications={"windows": pv_local},
        executable_candidates_by_os={"windows": ()},
        config_path_templates_by_os={"windows": ()},
        conformance_suite_version="2.0"
    )
    registry.register(adp_local, man_local)

    # 1. Matching auth boundary succeeds
    req_ok = AdapterResolutionRequest(
        target_os="windows",
        project_id="p_bound",
        allowed_verification_levels=(VerificationLevel.STATIC_ONLY,),
        allowed_auth_boundaries=(AuthBoundaryType.USER_LOCAL,),
        allowed_billing_boundaries=(BillingBoundaryType.USER_SUBSCRIPTION,),
        auth_context_id="account:local-a",
        billing_context_id="subscription:team-a"
    )
    assert registry.resolve(req_ok).decision_status == ResolutionStatus.SELECTED

    # 2. Mismatched auth boundary rejected
    req_bad_auth = AdapterResolutionRequest(
        target_os="windows",
        project_id="p_bound",
        allowed_verification_levels=(VerificationLevel.STATIC_ONLY,),
        allowed_auth_boundaries=(AuthBoundaryType.HOST_MANAGED,),
        auth_context_id="account:local-a",
        billing_context_id="subscription:team-a"
    )
    d_bad_auth = registry.resolve(req_bad_auth)
    assert d_bad_auth.decision_status == ResolutionStatus.UNSUPPORTED
    assert "Auth boundary" in d_bad_auth.reason

    # 3. Mismatched billing boundary rejected
    req_bad_bill = AdapterResolutionRequest(
        target_os="windows",
        project_id="p_bound",
        allowed_verification_levels=(VerificationLevel.STATIC_ONLY,),
        allowed_billing_boundaries=(BillingBoundaryType.API_KEY,),
        auth_context_id="account:local-a",
        billing_context_id="subscription:team-a"
    )
    d_bad_bill = registry.resolve(req_bad_bill)
    assert d_bad_bill.decision_status == ResolutionStatus.UNSUPPORTED
    assert "Billing boundary" in d_bad_bill.reason

    # 4. Same boundary type but a different account/subscription must be rejected
    req_bad_context = AdapterResolutionRequest(
        target_os="windows",
        project_id="p_bound",
        allowed_verification_levels=(VerificationLevel.STATIC_ONLY,),
        allowed_auth_boundaries=(AuthBoundaryType.USER_LOCAL,),
        allowed_billing_boundaries=(BillingBoundaryType.USER_SUBSCRIPTION,),
        auth_context_id="account:local-b",
        billing_context_id="subscription:team-b"
    )
    d_bad_context = registry.resolve(req_bad_context)
    assert d_bad_context.decision_status == ResolutionStatus.UNSUPPORTED
    assert "Auth context ID" in d_bad_context.reason

    # 5. Omitting context IDs also fails closed for a context-bound adapter
    req_missing_context = AdapterResolutionRequest(
        target_os="windows",
        project_id="p_bound",
        allowed_verification_levels=(VerificationLevel.STATIC_ONLY,),
        allowed_auth_boundaries=(AuthBoundaryType.USER_LOCAL,),
        allowed_billing_boundaries=(BillingBoundaryType.USER_SUBSCRIPTION,)
    )
    assert registry.resolve(req_missing_context).decision_status == ResolutionStatus.UNSUPPORTED


def test_registry_thread_safety():
    registry = AdapterRegistry(context_id="p_thread")
    errors = []

    def worker(idx):
        try:
            aid = f"thread_adapter_{idx}"
            adp = StandardTestFakeAdapter(adapter_id=aid)
            man = create_standard_fake_manifest(aid)
            registry.register(adp, man)
            got = registry.get(aid)
            assert got is adp
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert len(registry.list_manifests()) == 10
