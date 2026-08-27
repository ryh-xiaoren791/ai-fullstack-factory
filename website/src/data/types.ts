export interface RoleMetric {
  role: string;
  label: string;
  calls: number;
  elapsed_sec: number;
  total_tokens: number;
}

export interface GeneratedCase {
  user_input: string;
  app_type: string;
  app_framework: string;
  elapsed_sec: number;
  file_count: number;
  total_tokens: number;
  total_calls: number;
  roles: RoleMetric[];
}

export interface CasesData {
  stats: {
    total_cases: number;
    web_cases: number;
    python_cases: number;
    avg_elapsed_sec: number;
  };
  cases: GeneratedCase[];
}
