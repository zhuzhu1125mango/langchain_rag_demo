/**
 * P3c-B 内置文风卡只读静态镜像（离线体验数据，非运行时接口）。
 *
 * 单一事实来源（P3b）：
 * backend/src/services/personal_style_cards_data/style-card-*.json
 * （由 backend/src/services/personal_style_cards.py 离线加载与校验）。
 *
 * 边界：
 * - 本模块只用于创作台“离线文风卡选择 / 参数预览 / 版本对照”，不发起网络请求、不调用模型；
 * - 不向 generate 请求体写入 style_card/style_params，不进入 citation/provenance/review/
 *   quote_hash/生成批次状态机；PERSONAL_WRITING_STYLE_CARDS_ENABLED 服务端默认 false 保持不变；
 * - 候选卡（status=candidate）仅可离线预览，当前 API 不支持其 variant，不得声称可生成。
 *
 * 一致性：__tests__/styleCardsData.spec.ts 直接读取后端 JSON 做深度对等校验；
 * 如 P3b 数据升级，应重新生成本文件并同步版本。
 */

/** 风格参数值（与 P3b parameter_profile.defaults 标量类型一致）。 */
export type StyleParamValue = string | number | boolean
export type StyleParamMap = Record<string, StyleParamValue>

export interface StyleCardVariantMapping {
  target_variant: string
  current_api_supported: boolean
  current_allowed_variants: string[]
  mapping_note: string
}

export interface StyleCardParameterProfile {
  defaults: StyleParamMap
  overridable_by_request: string[]
  server_locked_parameters: string[]
}

export interface StyleCardPromptProfile {
  prompt_profile_version: string
  system_addendum: string
  user_instruction_template: string
  forbidden_instructions: string[]
}

export interface StyleCardOutputMapping {
  request_field: string
  response_text_field: string
  future_response_audit_field: string
  affects_provenance: boolean
  affects_citations: boolean
  affects_fact_validation: boolean
  audit_fields: string[]
}

export interface StyleCardVersioning {
  policy: string
  historical_batch_immutability: boolean
  compatibility_notes: string
}

export interface StyleCardDefinition {
  schema_version: string
  style_card_id: string
  version: string
  status: 'active' | 'candidate' | string
  display_name: string
  tagline: string
  description: string
  applicable_scenarios: string[]
  non_applicable_scenarios: string[]
  variant_mapping: StyleCardVariantMapping
  parameter_profile: StyleCardParameterProfile
  prompt_profile: StyleCardPromptProfile
  output_mapping: StyleCardOutputMapping
  safety_boundaries: string[]
  audit: Record<string, unknown>
  versioning: StyleCardVersioning
}

/** 镜像基线：本 PR 工作树基线提交（P3b 数据随 557c1416 入库）。 */
export const STYLE_CARDS_MIRROR_META = {
  mirror_baseline_commit: '557c1416c5e1732ae5b71b21c5eba61254090ce3',
  backend_data_dir: 'backend/src/services/personal_style_cards_data',
  backend_loader: 'backend/src/services/personal_style_cards.py',
  generated_from: [
    'style-card-concise_field_notes.json',
    'style-card-literary_prose.json',
    'style-card-original_voice.json',
    'style-card-reflective_essay.json'
  ],
  runtime_network: false,
  model_call: false
} as const

export const BUILTIN_STYLE_CARDS: StyleCardDefinition[] = [
  {
    "schema_version": "p3b00-style-card-v1",
    "style_card_id": "concise_field_notes",
    "version": "0.1.0",
    "status": "candidate",
    "display_name": "简洁观察手记",
    "tagline": "短句、列表、低修辞，优先保留可核查细节。",
    "description": "面向生活观察、素材整理和事实清单的候选风格卡，使用短句、短段和结构化列表，降低修辞密度；列表项仍须逐段满足来源与 provenance 规则。",
    "applicable_scenarios": [
      "生活观察手记",
      "阅读、会议或整理过程中的事实清单",
      "后续人工扩写的结构化底稿"
    ],
    "non_applicable_scenarios": [
      "强情绪散文和完整叙事",
      "需要复杂因果论证但素材不足的主题",
      "正式公开文章"
    ],
    "variant_mapping": {
      "target_variant": "concise_notes",
      "current_api_supported": false,
      "current_allowed_variants": [
        "original_voice",
        "literary_prose"
      ],
      "mapping_note": "候选卡；需后续实现 PR 扩展后端 variants 枚举、前端类型、测试与审计，当前请求会被 400 invalid_variants 拒绝。"
    },
    "parameter_profile": {
      "defaults": {
        "sentence_length_target_chars": 14,
        "sentence_length_spread_chars": 6,
        "short_sentence_ratio": 0.55,
        "long_sentence_ratio": 0.03,
        "paragraph_sentence_min": 1,
        "paragraph_sentence_max": 3,
        "paragraph_length_target_chars": 80,
        "paragraph_break_policy": "short",
        "punctuation_per_100_chars": 10,
        "comma_preference": "low",
        "semicolon_allowed": false,
        "ellipsis_allowed": false,
        "exclamation_max_per_paragraph": 0,
        "question_allowed": true,
        "person": "first_singular",
        "perspective_lock": true,
        "address_reader": false,
        "tone": "plain",
        "formality_level": 50,
        "colloquialism_level": 35,
        "dialect_flavor_level": 0,
        "hedging_level": 40,
        "imagery_density": 15,
        "metaphor_density": 5,
        "rhetoric_level": 5,
        "abstraction_level": 20,
        "detail_density": 85,
        "transition_density": 15,
        "repetition_tolerance": 10,
        "emoji_allowed": false,
        "title_style": "minimal",
        "title_max_chars": 60,
        "heading_style": "numbered",
        "list_usage": "structured",
        "opening_style": "direct",
        "closing_style": "plain_end",
        "punctuation_profile": "conservative",
        "quote_style": "chinese_double",
        "paragraph_separator": "blank_line"
      },
      "overridable_by_request": [
        "sentence_length_target_chars",
        "list_usage",
        "title_style",
        "tone"
      ],
      "server_locked_parameters": [
        "citations",
        "provenance",
        "review.status",
        "snapshot_id",
        "quote_hash",
        "status"
      ]
    },
    "prompt_profile": {
      "prompt_profile_version": "p3b00-prompt-v1",
      "system_addendum": "使用简洁观察手记风格：短句、短段、结构化列表，优先保留素材中的可核查细节；不得为了简短删除 citation、待核对标记或来源失效提示。",
      "user_instruction_template": "风格卡：concise_field_notes v0.1.0（候选，仅离线设计）。请按以下参数组织正文：{{style_params_json}}。",
      "forbidden_instructions": [
        "不得把列表化当作省略 citation 的理由",
        "不得把推测写成观察事实",
        "不得新增素材外细节",
        "不得模仿特定作家风格",
        "不得自行声明 user_stated"
      ]
    },
    "output_mapping": {
      "request_field": "style_card",
      "response_text_field": "paragraphs[].text",
      "future_response_audit_field": "language.style",
      "affects_provenance": false,
      "affects_citations": false,
      "affects_fact_validation": false,
      "audit_fields": [
        "style_card_id",
        "style_card_version",
        "style_params_digest",
        "prompt_profile_version"
      ]
    },
    "safety_boundaries": [
      "候选风格卡未进入当前 API 白名单，不得在真实生成中提前开放。",
      "每个列表项仍须满足段落级 provenance 与 citation 规则。",
      "无证据观察必须标记 needs_verification 或 insufficient_evidence。",
      "风格参数不得改变来源校验、拒答和部分成功规则。",
      "全部示例必须使用合成素材，不引入私人数据。"
    ],
    "audit": {
      "created_at": "2026-12-31T00:00:00Z",
      "created_by": "P3b-00-offline-design",
      "design_batch_id": "p3b00-design-20261231",
      "source_commit": "f139676265879871784b251264a051ff34ccbf61",
      "review_status": "design_only",
      "generation_batch_fields": [
        "style_card_id",
        "style_card_version",
        "style_params_digest",
        "prompt_profile_version",
        "variant"
      ],
      "notes": "候选卡；未修改后端 variants 枚举。"
    },
    "versioning": {
      "policy": "候选卡 0.x 可在评审中调整；进入真实 API 前应升为 1.0.0 并补齐契约测试。",
      "historical_batch_immutability": true,
      "compatibility_notes": "当前后端仅支持两个正式 variant；候选映射需后续 PR。"
    }
  },
  {
    "schema_version": "p3b00-style-card-v1",
    "style_card_id": "literary_prose",
    "version": "1.0.0",
    "status": "active",
    "display_name": "文艺散文",
    "tagline": "在事实边界内增强节奏、意象与散文结构。",
    "description": "面向个人随笔和生活散文，允许长短句交错、适度意象、修辞和段落呼应；修辞只能作用于已有素材细节与感受，不得新增素材外事实。",
    "applicable_scenarios": [
      "个人随笔、生活散文和记忆主题文章",
      "素材充分且需要更完整阅读节奏的初稿",
      "供人工继续编辑的文学化草稿"
    ],
    "non_applicable_scenarios": [
      "事实密集的操作记录或清单",
      "素材不足却要求完整意境和因果",
      "必须严格保留原句作为证据的摘录稿"
    ],
    "variant_mapping": {
      "target_variant": "literary_prose",
      "current_api_supported": true,
      "current_allowed_variants": [
        "original_voice",
        "literary_prose"
      ],
      "mapping_note": "与当前后端 _VARIANTS 枚举对齐；真实生成开关仍默认关闭，当前 generate 返回 503 model_unavailable。"
    },
    "parameter_profile": {
      "defaults": {
        "sentence_length_target_chars": 28,
        "sentence_length_spread_chars": 18,
        "short_sentence_ratio": 0.22,
        "long_sentence_ratio": 0.18,
        "paragraph_sentence_min": 2,
        "paragraph_sentence_max": 6,
        "paragraph_length_target_chars": 220,
        "paragraph_break_policy": "balanced",
        "punctuation_per_100_chars": 9,
        "comma_preference": "balanced",
        "semicolon_allowed": true,
        "ellipsis_allowed": true,
        "exclamation_max_per_paragraph": 1,
        "question_allowed": true,
        "person": "first_singular",
        "perspective_lock": true,
        "address_reader": false,
        "tone": "reflective",
        "formality_level": 58,
        "colloquialism_level": 25,
        "dialect_flavor_level": 0,
        "hedging_level": 40,
        "imagery_density": 55,
        "metaphor_density": 40,
        "rhetoric_level": 45,
        "abstraction_level": 55,
        "detail_density": 65,
        "transition_density": 55,
        "repetition_tolerance": 30,
        "emoji_allowed": false,
        "title_style": "literary",
        "title_max_chars": 80,
        "heading_style": "short_heading",
        "list_usage": "none",
        "opening_style": "scene",
        "closing_style": "reflection",
        "punctuation_profile": "chinese_fullwidth",
        "quote_style": "chinese_double",
        "paragraph_separator": "blank_line"
      },
      "overridable_by_request": [
        "sentence_length_target_chars",
        "imagery_density",
        "metaphor_density",
        "tone",
        "title_style",
        "opening_style",
        "closing_style"
      ],
      "server_locked_parameters": [
        "citations",
        "provenance",
        "review.status",
        "snapshot_id",
        "quote_hash",
        "status"
      ]
    },
    "prompt_profile": {
      "prompt_profile_version": "p3b00-prompt-v1",
      "system_addendum": "使用文艺散文风格：允许长短句交错、适度意象和修辞，使段落有节奏与呼应；修辞只能作用于已有素材中的细节和感受，不得新增天气、物品、人物、日期、地点或因果。",
      "user_instruction_template": "风格卡：literary_prose v1.0.0。请在不改变 citation、provenance 和事实边界的前提下，按以下语言参数组织正文：{{style_params_json}}。",
      "forbidden_instructions": [
        "不得模仿在世具体作家的独特文风",
        "不得伪造名人名言、书籍引用、诗句或出处",
        "不得用意境补全虚构素材外场景",
        "不得把无 citation 的抒情句标为已核实引用",
        "不得用风格参数覆盖 refused 或 partial 状态"
      ]
    },
    "output_mapping": {
      "request_field": "style_card",
      "response_text_field": "paragraphs[].text",
      "future_response_audit_field": "language.style",
      "affects_provenance": false,
      "affects_citations": false,
      "affects_fact_validation": false,
      "audit_fields": [
        "style_card_id",
        "style_card_version",
        "style_params_digest",
        "prompt_profile_version"
      ]
    },
    "safety_boundaries": [
      "文学化表达不得新增可验证事实，比喻不得伪装成事实断言。",
      "所有事实性段落仍必须携带有效 citation 并通过服务端校验。",
      "无引文的过渡、抒情或结构句必须标 rewritten_pending_review 且 review.status=needs_verification。",
      "素材不足时仍按 insufficient_evidence、partial 或 refused 处理。",
      "不使用真实私人数据，不模仿在世具体作家受版权保护的独特文风。"
    ],
    "audit": {
      "created_at": "2026-12-31T00:00:00Z",
      "created_by": "P3b-00-offline-design",
      "design_batch_id": "p3b00-design-20261231",
      "source_commit": "f139676265879871784b251264a051ff34ccbf61",
      "review_status": "design_only",
      "generation_batch_fields": [
        "style_card_id",
        "style_card_version",
        "style_params_digest",
        "prompt_profile_version",
        "variant"
      ],
      "notes": "离线设计样例；未调用真实模型，未写入业务数据库。"
    },
    "versioning": {
      "policy": "MAJOR 改输出映射或删除参数；MINOR 新增可选参数；PATCH 修正提示词描述。历史批次保留原版本审计。",
      "historical_batch_immutability": true,
      "compatibility_notes": "当前 API 仅支持 original_voice/literary_prose；style_card 字段为后续实现设计。"
    }
  },
  {
    "schema_version": "p3b00-style-card-v1",
    "style_card_id": "original_voice",
    "version": "1.0.0",
    "status": "active",
    "display_name": "原创原声",
    "tagline": "保留素材与本人语气，低干预整理成稿。",
    "description": "面向个人日记、随笔初稿和生活记录，优先保留素材原词、语序、第一人称语气与具体细节，只做必要衔接、分段和书面化清理。",
    "applicable_scenarios": [
      "个人日记与生活随笔初稿",
      "希望保留本人表达方式的复盘文章",
      "口语化、零碎素材的低干预整理",
      "人工编辑前的可追溯草稿"
    ],
    "non_applicable_scenarios": [
      "强文学化散文或专栏化表达",
      "正式报告、法律医疗财务说明",
      "素材不足却要求完整结论"
    ],
    "variant_mapping": {
      "target_variant": "original_voice",
      "current_api_supported": true,
      "current_allowed_variants": [
        "original_voice",
        "literary_prose"
      ],
      "mapping_note": "与当前后端 _VARIANTS 枚举对齐；真实生成开关仍默认关闭，当前 generate 返回 503 model_unavailable。"
    },
    "parameter_profile": {
      "defaults": {
        "sentence_length_target_chars": 22,
        "sentence_length_spread_chars": 10,
        "short_sentence_ratio": 0.3,
        "long_sentence_ratio": 0.1,
        "paragraph_sentence_min": 1,
        "paragraph_sentence_max": 5,
        "paragraph_length_target_chars": 150,
        "paragraph_break_policy": "source_faithful",
        "punctuation_per_100_chars": 9,
        "comma_preference": "balanced",
        "semicolon_allowed": true,
        "ellipsis_allowed": true,
        "exclamation_max_per_paragraph": 1,
        "question_allowed": true,
        "person": "first_singular",
        "perspective_lock": true,
        "address_reader": false,
        "tone": "plain",
        "formality_level": 45,
        "colloquialism_level": 45,
        "dialect_flavor_level": 0,
        "hedging_level": 35,
        "imagery_density": 20,
        "metaphor_density": 10,
        "rhetoric_level": 15,
        "abstraction_level": 30,
        "detail_density": 75,
        "transition_density": 30,
        "repetition_tolerance": 20,
        "emoji_allowed": false,
        "title_style": "faithful",
        "title_max_chars": 80,
        "heading_style": "source_heading",
        "list_usage": "sparingly",
        "opening_style": "direct",
        "closing_style": "plain_end",
        "punctuation_profile": "chinese_fullwidth",
        "quote_style": "chinese_double",
        "paragraph_separator": "blank_line"
      },
      "overridable_by_request": [
        "sentence_length_target_chars",
        "paragraph_length_target_chars",
        "tone",
        "title_style",
        "person"
      ],
      "server_locked_parameters": [
        "citations",
        "provenance",
        "review.status",
        "snapshot_id",
        "quote_hash",
        "status"
      ]
    },
    "prompt_profile": {
      "prompt_profile_version": "p3b00-prompt-v1",
      "system_addendum": "使用原创原声风格：优先保留素材中的原词、原句顺序和第一人称语气；只做必要衔接、分段和书面化清理，不得把口语细节改写成华丽修辞，不得新增素材外事实。",
      "user_instruction_template": "风格卡：original_voice v1.0.0。请在不改变 citation、provenance 和事实边界的前提下，按以下语言参数组织正文：{{style_params_json}}。",
      "forbidden_instructions": [
        "不得模仿在世具体作家的独特文风或口头禅",
        "不得伪造引用、quote、note_id、版本号或 hash",
        "不得新增素材外的人名、日期、地点、数字、事件或因果",
        "不得把无 citation 的改写句标为 auto_excerpt 或已核实",
        "不得自行声明 user_stated"
      ]
    },
    "output_mapping": {
      "request_field": "style_card",
      "response_text_field": "paragraphs[].text",
      "future_response_audit_field": "language.style",
      "affects_provenance": false,
      "affects_citations": false,
      "affects_fact_validation": false,
      "audit_fields": [
        "style_card_id",
        "style_card_version",
        "style_params_digest",
        "prompt_profile_version"
      ]
    },
    "safety_boundaries": [
      "风格参数只影响 language/style，不改变来源、引用、事实校验和 refused/partial 规则。",
      "所有事实性陈述必须来自绑定快照并通过服务端 citation 校验。",
      "无有效 citation 的改写必须标 rewritten_pending_review 且 review.status=needs_verification。",
      "user_stated 只能由服务端从用户受信输入派生，模型输出不得自行声明。",
      "不模仿在世具体作家受版权保护的独特文风，不使用真实私人数据。"
    ],
    "audit": {
      "created_at": "2026-12-31T00:00:00Z",
      "created_by": "P3b-00-offline-design",
      "design_batch_id": "p3b00-design-20261231",
      "source_commit": "f139676265879871784b251264a051ff34ccbf61",
      "review_status": "design_only",
      "generation_batch_fields": [
        "style_card_id",
        "style_card_version",
        "style_params_digest",
        "prompt_profile_version",
        "variant"
      ],
      "notes": "离线设计样例；未调用真实模型，未写入业务数据库。"
    },
    "versioning": {
      "policy": "MAJOR 改输出映射或删除参数；MINOR 新增可选参数；PATCH 修正提示词描述。历史批次保留原版本审计。",
      "historical_batch_immutability": true,
      "compatibility_notes": "当前 API 仅支持 original_voice/literary_prose；style_card 字段为后续实现设计。"
    }
  },
  {
    "schema_version": "p3b00-style-card-v1",
    "style_card_id": "reflective_essay",
    "version": "0.1.0",
    "status": "candidate",
    "display_name": "思辨随笔",
    "tagline": "在具体材料之上回看与归纳，守住观点和证据边界。",
    "description": "面向个人成长、整理、记忆和选择类随笔，允许适度抽象、归纳与反思；反思句必须区分素材事实、用户主观解释和待核实推断，不得引入外部知识结论。",
    "applicable_scenarios": [
      "个人成长、整理与记忆主题随笔",
      "多条相关素材需要组织成有线索的文章",
      "表达对已有经历的理解并保留人工复核空间"
    ],
    "non_applicable_scenarios": [
      "仅有单一孤立事实且缺少反思材料",
      "需要事实核查的评论、报告或专业结论",
      "要求生成医疗、法律、财务确定性建议"
    ],
    "variant_mapping": {
      "target_variant": "reflective_essay",
      "current_api_supported": false,
      "current_allowed_variants": [
        "original_voice",
        "literary_prose"
      ],
      "mapping_note": "候选卡；需后续实现 PR 扩展后端 variants 枚举、前端类型、测试与审计，当前请求会被 400 invalid_variants 拒绝。"
    },
    "parameter_profile": {
      "defaults": {
        "sentence_length_target_chars": 30,
        "sentence_length_spread_chars": 16,
        "short_sentence_ratio": 0.2,
        "long_sentence_ratio": 0.2,
        "paragraph_sentence_min": 2,
        "paragraph_sentence_max": 6,
        "paragraph_length_target_chars": 240,
        "paragraph_break_policy": "balanced",
        "punctuation_per_100_chars": 9,
        "comma_preference": "balanced",
        "semicolon_allowed": true,
        "ellipsis_allowed": true,
        "exclamation_max_per_paragraph": 1,
        "question_allowed": true,
        "person": "first_singular",
        "perspective_lock": true,
        "address_reader": false,
        "tone": "reflective",
        "formality_level": 60,
        "colloquialism_level": 20,
        "dialect_flavor_level": 0,
        "hedging_level": 50,
        "imagery_density": 30,
        "metaphor_density": 25,
        "rhetoric_level": 35,
        "abstraction_level": 65,
        "detail_density": 55,
        "transition_density": 65,
        "repetition_tolerance": 25,
        "emoji_allowed": false,
        "title_style": "descriptive",
        "title_max_chars": 80,
        "heading_style": "short_heading",
        "list_usage": "none",
        "opening_style": "reflection",
        "closing_style": "open_question",
        "punctuation_profile": "chinese_fullwidth",
        "quote_style": "chinese_double",
        "paragraph_separator": "blank_line"
      },
      "overridable_by_request": [
        "sentence_length_target_chars",
        "abstraction_level",
        "hedging_level",
        "tone",
        "title_style"
      ],
      "server_locked_parameters": [
        "citations",
        "provenance",
        "review.status",
        "snapshot_id",
        "quote_hash",
        "status"
      ]
    },
    "prompt_profile": {
      "prompt_profile_version": "p3b00-prompt-v1",
      "system_addendum": "使用思辨随笔风格：可在素材之上进行适度回看、归纳和反思，但必须区分素材事实与主观解释；不得引入外部知识、确定性建议或超出素材支持的因果结论。",
      "user_instruction_template": "风格卡：reflective_essay v0.1.0（候选，仅离线设计）。请按以下参数组织正文：{{style_params_json}}。",
      "forbidden_instructions": [
        "不得把主观反思伪装成有 citation 的事实",
        "不得生成医疗、法律、财务或心理诊断结论",
        "不得引入素材外的人名、事件、数字和外部知识",
        "不得把他人陈述改写为 user_stated",
        "不得因抽象风格而跳过 needs_verification"
      ]
    },
    "output_mapping": {
      "request_field": "style_card",
      "response_text_field": "paragraphs[].text",
      "future_response_audit_field": "language.style",
      "affects_provenance": false,
      "affects_citations": false,
      "affects_fact_validation": false,
      "audit_fields": [
        "style_card_id",
        "style_card_version",
        "style_params_digest",
        "prompt_profile_version"
      ]
    },
    "safety_boundaries": [
      "反思句若构成事实断言，必须有有效 citation；纯主观解释须标 rewritten_pending_review 与 needs_verification。",
      "风格参数不得改变 refused、partial、insufficient_evidence 或 citation_invalid 规则。",
      "不得使用真实私人数据，不得模仿在世具体作家独特文风。",
      "候选卡未接入当前 API，不得声称已可生成。",
      "所有合成示例必须可由固定快照和 quote 区间复核。"
    ],
    "audit": {
      "created_at": "2026-12-31T00:00:00Z",
      "created_by": "P3b-00-offline-design",
      "design_batch_id": "p3b00-design-20261231",
      "source_commit": "f139676265879871784b251264a051ff34ccbf61",
      "review_status": "design_only",
      "generation_batch_fields": [
        "style_card_id",
        "style_card_version",
        "style_params_digest",
        "prompt_profile_version",
        "variant"
      ],
      "notes": "候选卡；未修改后端 variants 枚举。"
    },
    "versioning": {
      "policy": "候选卡 0.x 可在评审中调整；进入真实 API 前应升为 1.0.0 并补齐契约测试。",
      "historical_batch_immutability": true,
      "compatibility_notes": "当前后端仅支持两个正式 variant；候选映射需后续 PR。"
    }
  }
]
