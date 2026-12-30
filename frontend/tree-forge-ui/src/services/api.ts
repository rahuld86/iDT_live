// API service for decision tree application

// Use environment variable at build time, fallback to relative path
const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || '/api';

// Import authService to get/clear tokens
import { authService } from './authService';

export interface UploadResponse {
  rows: number;
  columns: number;
  sample: Record<string, any>[];
  columnsList: string[];
}

export interface ApiError {
  message: string;
  status?: number;
}

/** Error raised for non-2xx responses; `message` is the server's own explanation. */
export class ApiRequestError extends Error {
  status: number;
  problems: string[];
  /** The full JSON error body (e.g. needs_data_file / expected_columns). */
  details: Record<string, any>;

  constructor(status: number, message: string, problems: string[] = [], details: Record<string, any> = {}) {
    super(message);
    this.name = 'ApiRequestError';
    this.status = status;
    this.problems = problems;
    this.details = details;
  }
}

const toApiError = (status: number, body: string): ApiRequestError => {
  try {
    const parsed = JSON.parse(body);
    if (parsed && typeof parsed.error === 'string') {
      return new ApiRequestError(status, parsed.error, Array.isArray(parsed.problems) ? parsed.problems : [], parsed);
    }
  } catch {
    // not JSON - fall through
  }
  return new ApiRequestError(status, `HTTP error! status: ${status}, message: ${body}`);
};

/** Readable message for any thrown value (used in toasts). */
export const errorMessage = (error: unknown, fallback = 'Something went wrong. Please try again.'): string => {
  if (error instanceof ApiRequestError) return error.message;
  if (error instanceof Error) {
    if (error.message.includes('Failed to fetch')) return 'Cannot connect to the server. Please make sure the backend is running.';
    return error.message || fallback;
  }
  return fallback;
};

export interface UploadResponseWithRenames extends UploadResponse {
  column_renames?: Record<string, string>;
  /** Automatic fixes made while reading the file (e.g. thousands separators removed). */
  notices?: string[];
}

export interface TargetInfo {
  distinct_count: number;
  missing_count: number;
  is_numeric: boolean;
  values: string[];
  /** 0 = binary classification, 1 = regression, null = neither fits */
  suggested_type: 0 | 1 | null;
  suggested_event: string | null;
}

export interface VariableInfo {
  var_type: 'numerical' | 'categorical';
  missing_count: number;
  missing_event_rate: number;
  node_count: number;
}

class ApiService {
  // Helper methods to get and clear auth token
  private getAuthToken(): string | null {
    return authService.getToken();
  }

  private clearAuth(): void {
    authService.logout();
  }

  /** Expired / invalid login: clear it and go back to the sign-in page. */
  private handleUnauthorized(endpoint: string): never {
    if (endpoint.includes('/login')) {
      throw new Error('Invalid username or password');
    }
    this.clearAuth();
    if (typeof window !== 'undefined' && window.location.pathname !== '/') {
      window.location.assign('/?expired=1');
    }
    throw new Error('Your session has expired. Please sign in again.');
  }

  // Make makeRequest public so authService can use it
  async makeRequest<T>(
    endpoint: string,
    options: RequestInit = {}
  ): Promise<T> {
    const url = `${API_BASE_URL}${endpoint}`;
    
    
    // Get auth token
    const token = this.getAuthToken();
    
    const defaultOptions: RequestInit = {
      headers: {
        'Content-Type': 'application/json',
      },
    };

    // Add Authorization header if token exists (except for login endpoint)
    if (token && !endpoint.includes('/login')) {
      (defaultOptions.headers as Record<string, string>)['Authorization'] = `Bearer ${token}`;
    }

    // If the body is FormData, don't set Content-Type header
    // Let the browser set it with the proper boundary
    if (options.body instanceof FormData) {
      const headers: Record<string, string> = {};
      if (token && !endpoint.includes('/login')) {
        headers['Authorization'] = `Bearer ${token}`;
      }
      defaultOptions.headers = headers;
    }

    const config = { ...defaultOptions, ...options };

    try {
      const response = await fetch(url, config);
      

      // Handle 401 Unauthorized - token invalid or expired
      if (response.status === 401) {
        this.handleUnauthorized(endpoint);
      }

      if (!response.ok) {
        const errorText = await response.text();
        console.error(`HTTP error response:`, errorText);
        throw toApiError(response.status, errorText);
      }

      let data;
      try {
        // Read response as text first to avoid "Response body is already used" error
        const responseText = await response.text();
        
        // Parse the JSON
        data = JSON.parse(responseText);
      } catch (jsonError) {
        console.error('JSON parsing error:', jsonError);
        throw new Error(`Invalid JSON response from server: ${jsonError.message}`);
      }
      return data;
    } catch (error) {
      console.error(`API request failed for ${endpoint}:`, error);
      throw error;
    }
  }

  async uploadFile(file: File | string): Promise<UploadResponseWithRenames> {
    if (typeof file === 'string') {
      // Handle URL case - send the URL as file path
      return this.makeRequest<UploadResponseWithRenames>('/upload', {
        method: 'POST',
        body: JSON.stringify({ file: file }),
      });
    } else {
      // Handle file upload case - use FormData for multipart upload
      const formData = new FormData();
      formData.append('file', file);
      
      const url = `${API_BASE_URL}/upload`;
      
      // Get auth token for file uploads
      const token = this.getAuthToken();
      const headers: Record<string, string> = {};
      if (token) {
        headers['Authorization'] = `Bearer ${token}`;
      }
      
      const response = await fetch(url, {
        method: 'POST',
        headers: headers,
        body: formData, // Use FormData for file uploads (don't set Content-Type header)
      });
      
      
      // Handle 401 Unauthorized
      if (response.status === 401) {
        this.handleUnauthorized("/upload");
      }
      
      if (!response.ok) {
        const errorText = await response.text();
        console.error(`File upload error response:`, errorText);
        throw toApiError(response.status, errorText);
      }
      
      let data;
      try {
        data = await response.json();
      } catch (jsonError) {
        console.error('JSON parsing error in file upload:', jsonError);
        // Clone the response to read the text without consuming the original stream
        const responseClone = response.clone();
        const responseText = await responseClone.text();
        console.error('Raw response text:', responseText);
        throw new Error(`Invalid JSON response from server: ${jsonError.message}`);
      }
      return data;
    }
  }

  async setTarget(target: string, regressionFlag: number = 0, eventValue?: string | null): Promise<{ message: string; warnings?: string[]; event_rate?: number }> {
    return this.makeRequest<{ message: string; warnings?: string[]; event_rate?: number }>('/setTarget', {
      method: 'POST',
      body: JSON.stringify({ target, regression_flag: regressionFlag, event_value: eventValue ?? null }),
    });
  }

  /** Facts about a candidate target across the whole file. */
  async targetInfo(target: string): Promise<TargetInfo> {
    return this.makeRequest<TargetInfo>('/targetInfo', {
      method: 'POST',
      body: JSON.stringify({ target }),
    });
  }

  async getTypes(): Promise<Record<string, string>> {
    return this.makeRequest<Record<string, string>>('/getTypes', {
      method: 'GET',
    });
  }

  async getDropSuggestions(): Promise<{ suggestions: Record<string, string> }> {
    return this.makeRequest<{ suggestions: Record<string, string> }>('/getDropSuggestions', {
      method: 'GET',
    });
  }

  async variableInfo(nodeNumber: number, variable: string): Promise<VariableInfo> {
    return this.makeRequest<VariableInfo>('/variableInfo', {
      method: 'POST',
      body: JSON.stringify({ node_number: nodeNumber, variable_name: variable }),
    });
  }

  async keepVariables(variables: Record<string, string>): Promise<{ columnsList: string[]; warnings?: string[] }> {
    return this.makeRequest<{ columnsList: string[]; warnings?: string[] }>('/keepVar', {
      method: 'POST',
      body: JSON.stringify(variables),
    });
  }

  async defineHyperparameters(params: {
    max_depth: number;
    min_node_split: number;
    min_leaf_size: number;
    max_branches: number;
    criteria: string;
    unique_var: number;
    monotonic: number;
  }): Promise<typeof params & { warnings?: string[] }> {
    return this.makeRequest<typeof params & { warnings?: string[] }>('/defineHP', {
      method: 'POST',
      body: JSON.stringify(params),
    });
  }

  async initTree(): Promise<{ node_master: any }> {
    return this.makeRequest<{ node_master: any }>('/initTree', {
      method: 'POST',
    });
  }

  async autoTree(): Promise<{ node_master: any }> {
    return this.makeRequest<{ node_master: any }>('/autoTree', {
      method: 'POST',
    });
  }

  async getTreeData(): Promise<{ node_master: any; column_renames?: Record<string, string> }> {
    return this.makeRequest<{ node_master: any; column_renames?: Record<string, string> }>('/getTreeData', {
      method: 'GET',
    });
  }

  async delSubTree(nodeNumber: number): Promise<{ message: string }> {
    return this.makeRequest<{ message: string }>('/delSubTree', {
      method: 'POST',
      body: JSON.stringify({ node_number: nodeNumber }),
    });
  }

  /** Replaces any existing subtree of the node in the same request. */
  async autoTrainSubTree(nodeNumber: number): Promise<{ node_master: any }> {
    return this.makeRequest<{ node_master: any }>('/autoTrainSubTree', {
      method: 'POST',
      body: JSON.stringify({ node_number: nodeNumber }),
    });
  }

  async findSplit(nodeNumber: number, replace = false): Promise<{ node_master: any }> {
    return this.makeRequest<{ node_master: any }>('/findSplit', {
      method: 'POST',
      body: JSON.stringify({ node_number: nodeNumber, replace }),
    });
  }

  /** Put back an earlier version of the tree (Undo). */
  async restoreTree(nodeMaster: unknown[]): Promise<{ node_master: any }> {
    return this.makeRequest<{ node_master: any }>('/restoreTree', {
      method: 'POST',
      body: JSON.stringify({ node_master: nodeMaster }),
    });
  }

  /** Replaces toNode's subtree with a copy of fromNode's (one request; safe on ancestors). */
  async copyNode(fromNode: number, toNode: number): Promise<{ node_master: any }> {
    return this.makeRequest<{ node_master: any }>('/copyNode', {
      method: 'POST',
      body: JSON.stringify({ from_node: fromNode, to_node: toNode }),
    });
  }

  async findVar(nodeNumber: number): Promise<{ top_vars: Array<{ variable: string; iv?: number; rmse?: number }> }> {
    return this.makeRequest<{ top_vars: Array<{ variable: string; iv?: number; rmse?: number }> }>('/findVar', {
      method: 'POST',
      body: JSON.stringify({ node_number: nodeNumber }),
    });
  }

  async bestSplit(nodeNumber: number, variable: string): Promise<{ best_split: Array<{ 
    all_records: number; 
    event_rate: number; 
    events: number; 
    list_values: string[]; 
    lower_bound: number | null; 
    missing: boolean; 
    upper_bound: number | null; 
    variable: string; 
  }> } & Partial<VariableInfo>> {
    return this.makeRequest<{ best_split: Array<{ 
      all_records: number; 
      event_rate: number; 
      events: number; 
      list_values: string[]; 
      lower_bound: number; 
      missing: boolean; 
      upper_bound: number; 
      variable: string; 
    }> } & Partial<VariableInfo>>('/bestSplit', {
      method: 'POST',
      body: JSON.stringify({ node_number: nodeNumber, variable_name: variable }),
    });
  }

  async evalSplit(nodeNumber: number, variable: string, splits: Array<{ lower_bound: number | null; upper_bound: number | null; list_values?: string | string[]; missing?: number }>): Promise<{ eval_split: Array<{ 
    all_records: number; 
    event_rate: number; 
    events: number; 
    list_values: string[]; 
    lower_bound: number; 
    missing: boolean; 
    upper_bound: number; 
    variable: string; 
  }> }> {
    return this.makeRequest<{ eval_split: Array<{ 
      all_records: number; 
      event_rate: number; 
      events: number; 
      list_values: string[]; 
      lower_bound: number; 
      missing: boolean; 
      upper_bound: number; 
      variable: string; 
    }> }>('/evalSplit', {
      method: 'POST',
      body: JSON.stringify({ 
        node_number: nodeNumber, 
        variable_name: variable,
        splits: splits
      }),
    });
  }

  /** Split a node. With replace, an existing subtree is replaced in the same request,
   *  so a rejected split leaves the tree unchanged. */
  async addNode(nodeNumber: number, variable: string, splits: Array<{ lower_bound: number | null; upper_bound: number | null; list_values?: string | string[]; missing?: number }>, replace = true): Promise<{ success: boolean; message: string }> {
    return this.makeRequest<{ success: boolean; message: string }>('/addNode', {
      method: 'POST',
      body: JSON.stringify({
        node_number: nodeNumber,
        variable_name: variable,
        splits: splits,
        replace,
      }),
    });
  }

  async downloadTree(s3Path?: string): Promise<{ 
    file_name: string;
    badflag: string;
    max_depth: string;
    min_node_split: string;
    min_leaf_size: string;
    max_branches: string;
    criteria: string;
    unique_var: string;
    monotonic: string;
    mapper: any;
    node_master: any;
  } | { message: string; s3_path: string }> {
    if (s3Path) {
      return this.makeRequest<{ message: string; s3_path: string }>('/downloadTree', {
        method: 'POST',
        body: JSON.stringify({ s3_path: s3Path }),
      });
    }
    return this.makeRequest<{ 
      file_name: string;
      badflag: string;
      max_depth: string;
      min_node_split: string;
      min_leaf_size: string;
      max_branches: string;
      criteria: string;
      unique_var: string;
      monotonic: string;
      mapper: any;
      node_master: any;
    }>('/downloadTree', {
      method: 'GET',
    });
  }

  async exportTree(s3Path?: string): Promise<any> {
    if (s3Path) {
      return this.makeRequest<{ message: string; s3_path: string }>('/exportTree', {
        method: 'POST',
        body: JSON.stringify({ s3_path: s3Path }),
      });
    }
    return this.makeRequest('/exportTree', {
      method: 'GET',
    });
  }

  async uploadFileToS3(content: string, filename: string, contentType: string, s3Path: string): Promise<{ message: string; s3_path: string }> {
    return this.makeRequest<{ message: string; s3_path: string }>('/uploadFileToS3', {
      method: 'POST',
      body: JSON.stringify({
        content,
        filename,
        content_type: contentType,
        s3_path: s3Path,
      }),
    });
  }

  async getImportDiagnostics(): Promise<{
    dataset_info: {
      rows: number;
      columns: number;
      sample_records: Record<string, any>[];
    };
    target_variable: string;
    columns_info: Array<{
      column_name: string;
      datatype: string;
      unique_values: number;
      sample_values: any[];
    }>;
    mapper_info: Array<{
      column_name: string;
      datatype: string;
    }>;
    hyperparameters: {
      max_depth: number;
      min_node_split: number;
      min_leaf_size: number;
      max_branches: number;
      criteria: string;
      unique_var: number;
      monotonic: number;
    };
    feature_columns: string[];
    df_for_tree_shape: [number, number] | null;
  }> {
    return this.makeRequest<{
      dataset_info: {
        rows: number;
        columns: number;
        sample_records: Record<string, any>[];
      };
      target_variable: string;
      columns_info: Array<{
        column_name: string;
        datatype: string;
        unique_values: number;
        sample_values: any[];
      }>;
      mapper_info: Array<{
        column_name: string;
        datatype: string;
      }>;
      hyperparameters: {
        max_depth: number;
        min_node_split: number;
        min_leaf_size: number;
        max_branches: number;
        criteria: string;
        unique_var: number;
        monotonic: number;
      };
      feature_columns: string[];
      df_for_tree_shape: [number, number] | null;
    }>('/getImportDiagnostics', {
      method: 'GET',
    });
  }

  /**
   * Import a CSV, or a saved tree JSON together with the CSV it was built on
   * (uploaded data is not kept on the server, so it must be supplied again).
   */
  async importTree(file: File | string, dataFile?: File | string): Promise<any> {
    if (typeof file === 'string') {
      // URL / S3 case - the data file is a URL / S3 path too
      return this.makeRequest<any>('/importTree', {
        method: 'POST',
        body: JSON.stringify({ file_name: file, ...(typeof dataFile === 'string' && dataFile ? { data_file: dataFile } : {}) }),
      });
    } else {
      // Handle file upload case - use FormData for multipart upload
      const formData = new FormData();
      formData.append('file', file);
      if (dataFile instanceof File) formData.append('data', dataFile);
      
      // Get auth token for FormData requests
      const token = this.getAuthToken();
      const url = `${API_BASE_URL}/importTree`;
      
      const headers: Record<string, string> = {};
      if (token) {
        headers['Authorization'] = `Bearer ${token}`;
      }
      
      const response = await fetch(url, {
        method: 'POST',
        headers: headers,
        body: formData,
      });
      
      // Handle 401 Unauthorized
      if (response.status === 401) {
        this.handleUnauthorized("/uploadFileToS3");
      }
      
      if (!response.ok) {
        const errorText = await response.text();
        throw toApiError(response.status, errorText);
      }
      
      const responseText = await response.text();
      return JSON.parse(responseText);
    }
  }

  async labelNode(nodeNumber: number, label: string): Promise<{ node_master: any }> {
    return this.makeRequest<{ node_master: any }>('/labelNode', {
      method: 'POST',
      body: JSON.stringify({ node_number: nodeNumber, label: label }),
    });
  }

  async getRegressionFlag(): Promise<{ regression_flag: number }> {
    return this.makeRequest<{ regression_flag: number }>('/getRegressionFlag', {
      method: 'GET',
    });
  }
}

export const apiService = new ApiService();
