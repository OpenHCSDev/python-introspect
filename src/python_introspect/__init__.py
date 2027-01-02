"""
python-introspect: Pure Python introspection toolkit

This package provides utilities for introspecting Python functions, methods,
dataclasses, and type hints.

Extensibility:
    Use register_namespace_provider() and register_type_resolver() to extend
    type resolution for framework-specific types (lazy configs, proxies, etc.)
"""

__version__ = "0.8.0"

from python_introspect.field_label import DeclaredDisplayLabel, FieldLabel, declared_field_label

from . import nominal
from .annotation_types import (
    coerce_enum_member,
    declared_enum_type,
    enum_import_path,
    enum_input_values,
    enum_member_names,
    enum_member_type,
    get_enum_from_list,
    is_enum_type,
    is_list_of_enums,
    is_union_type,
    make_optional,
    optional_member_type,
    resolve_annotated,
    resolve_optional,
)
from .callable_declaration import callable_declaration_kwargs
from .choices import AnnotationChoices, declared_annotation_choices
from .dataclass_projection import (
    dataclass_from_mapping,
    project_dataclass,
)
from .enableable import (
    Enableable,
    is_enableable,
    mark_enableable,
)
from .environment_projection import (
    EnvironmentVariable,
    overlay_dataclass_from_environment,
)
from .exceptions import (
    DocstringParsingError,
    IntrospectionError,
    SignatureAnalysisError,
    TypeResolutionError,
)
from .jsonable import (
    JsonDecodable,
    JsonObject,
    JsonScalar,
    JsonValue,
    MemberFamily,
    RegisteredClassChoices,
    SubclassTypeChoices,
    registered_class_from_key,
    to_jsonable,
)
from .program_graph import (
    AstPatternSite,
    CapabilityKey,
    ClassCompressionCluster,
    FunctionFact,
    ParsedModule,
    ProgramGraph,
    RemovableClassLedger,
    SharedCapabilityBundle,
    StrataPolicy,
    StratumSpec,
    TypedAttributeSite,
    TypeSwitchSite,
    is_zero_arg_constant_method,
    split_camel_phrase_tokens,
)
from .public_api import (
    declared_public_names,
    exported_public_names,
    is_declared_public_name,
    lazy_exports,
    public_names_from_objects,
)
from .relation_factorization import (
    CERTIFICATE_SCHEMA,
    COVER_TIE_BREAK,
    LEXICAL_TIE_BREAK,
    PARENT_TIE_BREAK,
    CrossingGapCertificate,
    ExactSearchLimitExceeded,
    ExactSearchLimits,
    FormalConceptSearchStatistics,
    LaminarRepairCertificate,
    LaminarSearchStatistics,
    OwnerInvalidationSurface,
    ProviderCoverCertificate,
    ProviderCoverSearchStatistics,
    ProviderRectangle,
    RelationFactorizationCertificate,
    RequiredRelation,
    RequiredRelationPair,
    SingleParentArrangement,
    certify_crossing_gap,
    disjoint_pair_thm45_lower_bound,
    extents_are_laminar,
    factor_laminar_relation,
    factor_provider_cover,
    pairwise_crossing_deficit,
)
from .runtime_parameter import RuntimeParameterDeclarationABC
from .shape_anti_unification import (
    ParameterizedTemplateBundle,
    TemplateSlotSpec,
    compute_parameterized_template_bundles_for_methods,
)
from .signature_analyzer import (
    DocstringExtractor,
    DocstringInfo,
    ParameterInfo,
    SignatureAnalyzer,
    # Plugin registration
    register_namespace_provider,
    register_type_resolver,
    set_signature_analysis_target,
    signature_analysis_target,
)
from .static_class_semantics import (
    NON_DATACLASS_POLICY,
    UNSLOTTED_LAYOUT,
    AttributeMember,
    DataclassOptions,
    DataclassPolicy,
    DeclarationForm,
    DeclaredSlotsLayout,
    DynamicMemberForm,
    DynamicRecordForm,
    ExplicitClassForm,
    FieldMember,
    InconsistentC3MroError,
    LookupConflict,
    MethodMember,
    NonDataclassPolicy,
    SlotsLayout,
    StaticClassDeclaration,
    StaticMemberDeclaration,
    StaticResolvedClass,
    UnslottedLayout,
    compute_c3_mro,
    extract_module_class_declarations,
    extract_module_import_bindings,
    extract_module_lazy_export_bindings,
    resolve_static_class_graph,
    verify_class_quotient_soundness,
)
from .unified_parameter_analyzer import (
    UnifiedParameterAnalyzer,
    add_parameter_exclusions,
    parameter_exclusions,
    set_parameter_exclusions,
)
from .validation import (
    AnnotatedDataclassValidationMixin,
    AnnotationValidationError,
    overlay_non_none_dataclass,
    validate_annotated_dataclass,
    validate_annotation_value,
)

__all__ = [
    "CERTIFICATE_SCHEMA",
    "COVER_TIE_BREAK",
    "LEXICAL_TIE_BREAK",
    # Static CPython class semantics
    "NON_DATACLASS_POLICY",
    "PARENT_TIE_BREAK",
    "UNSLOTTED_LAYOUT",
    # Runtime annotation validation
    "AnnotatedDataclassValidationMixin",
    "AnnotationChoices",
    "AnnotationValidationError",
    "AstPatternSite",
    "AttributeMember",
    "CapabilityKey",
    "ClassCompressionCluster",
    "CrossingGapCertificate",
    "DataclassOptions",
    "DataclassPolicy",
    "DeclarationForm",
    "DeclaredDisplayLabel",
    "DeclaredSlotsLayout",
    "DocstringExtractor",
    "DocstringInfo",
    "DocstringParsingError",
    "DynamicMemberForm",
    "DynamicRecordForm",
    # Enableable
    "Enableable",
    # Environment projection
    "EnvironmentVariable",
    "ExactSearchLimitExceeded",
    "ExactSearchLimits",
    "ExplicitClassForm",
    "FieldLabel",
    "FieldMember",
    "FormalConceptSearchStatistics",
    "FunctionFact",
    "InconsistentC3MroError",
    # Exceptions
    "IntrospectionError",
    "JsonDecodable",
    # JSON-native projection
    "JsonObject",
    "JsonScalar",
    "JsonValue",
    "LaminarRepairCertificate",
    "LaminarSearchStatistics",
    "LookupConflict",
    "MemberFamily",
    "MethodMember",
    "NonDataclassPolicy",
    "OwnerInvalidationSurface",
    "ParameterInfo",
    "ParameterizedTemplateBundle",
    "ParsedModule",
    "ProgramGraph",
    "ProviderCoverCertificate",
    "ProviderCoverSearchStatistics",
    "ProviderRectangle",
    "RegisteredClassChoices",
    "RelationFactorizationCertificate",
    "RemovableClassLedger",
    "RequiredRelation",
    "RequiredRelationPair",
    # Runtime-supplied callable parameters
    "RuntimeParameterDeclarationABC",
    "SharedCapabilityBundle",
    "SignatureAnalysisError",
    # Signature analysis
    "SignatureAnalyzer",
    "SingleParentArrangement",
    "SlotsLayout",
    "StaticClassDeclaration",
    "StaticMemberDeclaration",
    "StaticResolvedClass",
    "StrataPolicy",
    "StratumSpec",
    "SubclassTypeChoices",
    "TemplateSlotSpec",
    "TypeResolutionError",
    "TypeSwitchSite",
    "TypedAttributeSite",
    # Unified analysis
    "UnifiedParameterAnalyzer",
    "UnslottedLayout",
    # Version
    "__version__",
    "add_parameter_exclusions",
    # Callable declarations
    "callable_declaration_kwargs",
    "certify_crossing_gap",
    # Annotation type operations
    "coerce_enum_member",
    "compute_c3_mro",
    "compute_parameterized_template_bundles_for_methods",
    # Dataclass projection
    "dataclass_from_mapping",
    "declared_annotation_choices",
    "declared_enum_type",
    "declared_field_label",
    # Module public surfaces
    "declared_public_names",
    "disjoint_pair_thm45_lower_bound",
    "enum_import_path",
    "enum_input_values",
    "enum_member_names",
    "enum_member_type",
    "exported_public_names",
    "extents_are_laminar",
    "extract_module_class_declarations",
    "extract_module_import_bindings",
    "extract_module_lazy_export_bindings",
    "factor_laminar_relation",
    "factor_provider_cover",
    "get_enum_from_list",
    "is_declared_public_name",
    "is_enableable",
    "is_enum_type",
    "is_list_of_enums",
    "is_union_type",
    "is_zero_arg_constant_method",
    "lazy_exports",
    "make_optional",
    "mark_enableable",
    # Nominal wire codec
    "nominal",
    "optional_member_type",
    "overlay_dataclass_from_environment",
    "overlay_non_none_dataclass",
    "pairwise_crossing_deficit",
    "parameter_exclusions",
    "project_dataclass",
    "public_names_from_objects",
    # Plugin registration
    "register_namespace_provider",
    "register_type_resolver",
    "registered_class_from_key",
    "resolve_annotated",
    "resolve_optional",
    "resolve_static_class_graph",
    "set_parameter_exclusions",
    "set_signature_analysis_target",
    "signature_analysis_target",
    "split_camel_phrase_tokens",
    "to_jsonable",
    "validate_annotated_dataclass",
    "validate_annotation_value",
    "verify_class_quotient_soundness",
]
