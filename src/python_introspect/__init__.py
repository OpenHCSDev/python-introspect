"""
python-introspect: Pure Python introspection toolkit

This package provides utilities for introspecting Python functions, methods,
dataclasses, and type hints.

Extensibility:
    Use register_namespace_provider() and register_type_resolver() to extend
    type resolution for framework-specific types (lazy configs, proxies, etc.)
"""

__version__ = "0.7.7"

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
from .public_api import (
    declared_public_names,
    exported_public_names,
    is_declared_public_name,
    lazy_exports,
    public_names_from_objects,
)
from .runtime_parameter import RuntimeParameterDeclarationABC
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
    "is_zero_arg_constant_method",
    "TypeSwitchSite",
    "TypedAttributeSite",
    "StratumSpec",
    "StrataPolicy",
    "SharedCapabilityBundle",
    "RemovableClassLedger",
    "ProgramGraph",
    "ParsedModule",
    "FunctionFact",
    "ClassCompressionCluster",
    "CapabilityKey",
    "AstPatternSite",
    # Static CPython class semantics
    "NON_DATACLASS_POLICY",
    "UNSLOTTED_LAYOUT",
    # Runtime annotation validation
    "AnnotatedDataclassValidationMixin",
    "AnnotationChoices",
    "AnnotationValidationError",
    "AttributeMember",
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
    "ExplicitClassForm",
    "FieldLabel",
    "FieldMember",
    "InconsistentC3MroError",
    # Exceptions
    "IntrospectionError",
    "JsonDecodable",
    # JSON-native projection
    "JsonObject",
    "JsonScalar",
    "JsonValue",
    "LookupConflict",
    "MemberFamily",
    "MethodMember",
    "NonDataclassPolicy",
    "ParameterInfo",
    "RegisteredClassChoices",
    "SubclassTypeChoices",
    # Runtime-supplied callable parameters
    "RuntimeParameterDeclarationABC",
    "SignatureAnalysisError",
    # Signature analysis
    "SignatureAnalyzer",
    "SlotsLayout",
    "StaticClassDeclaration",
    "StaticMemberDeclaration",
    "StaticResolvedClass",
    "TypeResolutionError",
    # Unified analysis
    "UnifiedParameterAnalyzer",
    "UnslottedLayout",
    # Version
    "__version__",
    "add_parameter_exclusions",
    # Callable declarations
    "callable_declaration_kwargs",
    # Annotation type operations
    "coerce_enum_member",
    "compute_c3_mro",
    # Dataclass projection
    "dataclass_from_mapping",
    "declared_annotation_choices",
    "declared_enum_type",
    "declared_field_label",
    # Module public surfaces
    "declared_public_names",
    "enum_import_path",
    "enum_input_values",
    "enum_member_names",
    "enum_member_type",
    "exported_public_names",
    "extract_module_class_declarations",
    "extract_module_import_bindings",
    "extract_module_lazy_export_bindings",
    "get_enum_from_list",
    "is_declared_public_name",
    "is_enableable",
    "is_enum_type",
    "is_list_of_enums",
    "is_union_type",
    "lazy_exports",
    "make_optional",
    "mark_enableable",
    # Nominal wire codec
    "nominal",
    "optional_member_type",
    "overlay_dataclass_from_environment",
    "overlay_non_none_dataclass",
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
    "to_jsonable",
    "validate_annotated_dataclass",
    "validate_annotation_value",
    "verify_class_quotient_soundness",
]
