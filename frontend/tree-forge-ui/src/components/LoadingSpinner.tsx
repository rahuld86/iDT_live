import iconImage from "@/assets/icon.png";

interface LoadingSpinnerProps {
  message?: string;
}

const LoadingSpinner = ({ message = "Please wait..." }: LoadingSpinnerProps) => {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-white">
      <div className="flex flex-col items-center gap-6">
        <div className="animate-pulse">
          <img
            src={iconImage}
            alt="Loading"
            className="w-32 h-32 object-contain"
          />
        </div>
        <p className="text-lg font-medium text-gray-700">{message}</p>
      </div>
    </div>
  );
};

export default LoadingSpinner;
