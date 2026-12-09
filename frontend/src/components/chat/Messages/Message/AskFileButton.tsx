import { MessageContext } from 'contexts/MessageContext';
import { Upload } from 'lucide-react';
import { useContext, useState } from 'react';

import { IAsk, IFileRef } from '@chainlit/react-client';

import { Translator } from '@/components/i18n';
import { useTranslation } from '@/components/i18n/Translator';
import { Button } from '@/components/ui/button';
import { Card } from '@/components/ui/card';

import { useUpload } from 'hooks/useUpload';

interface UploadState {
  progress: number;
  uploaded: boolean;
  cancel: () => void;
  fileRef?: IFileRef;
}

interface _AskFileButtonProps {
  askUser: IAsk;
  parentId?: string;
  uploadFile: (
    file: File,
    onProgress: (progress: number) => void,
    parentId?: string
  ) => {
    xhr: XMLHttpRequest;
    promise: Promise<IFileRef>;
  };
  onError: (error: string) => void;
}

const CircularProgress = ({ value }: { value: number }) => {
  const size = 24;
  const strokeWidth = 2;
  const radius = (size - strokeWidth) / 2;
  const circumference = 2 * Math.PI * radius;
  const strokeDashoffset = circumference - (value / 100) * circumference;

  return (
    <div className="relative inline-flex items-center justify-center">
      <svg
        className="absolute"
        width={size}
        height={size}
        viewBox={`0 0 ${size} ${size}`}
      >
        <circle
          className="text-muted-foreground/20"
          cx={size / 2}
          cy={size / 2}
          r={radius}
          fill="none"
          strokeWidth={strokeWidth}
          stroke="currentColor"
        />
        <circle
          className="text-primary transition-all duration-300 ease-in-out"
          cx={size / 2}
          cy={size / 2}
          r={radius}
          fill="none"
          strokeWidth={strokeWidth}
          stroke="currentColor"
          strokeLinecap="round"
          strokeDasharray={circumference}
          strokeDashoffset={strokeDashoffset}
          transform={`rotate(-90 ${size / 2} ${size / 2})`}
        />
      </svg>
    </div>
  );
};

interface SucceededUpload {
  key: string;
  fileRef: IFileRef;
}

// A file's identity across retries: the user re-selects the same files,
// which creates new File objects, so match on name, size and last
// modified time.
const fileKey = (file: File) =>
  `${file.name}|${file.size}|${file.lastModified}`;

// The files in `files` that still need uploading: those with no
// successful upload yet, counting occurrences so the same file selected
// twice is uploaded twice.
const pendingFiles = (files: File[], succeeded: SucceededUpload[]): File[] => {
  const used = new Map<string, number>();
  return files.filter((file) => {
    const key = fileKey(file);
    const have = succeeded.filter((s) => s.key === key).length;
    const consumed = used.get(key) ?? 0;
    if (consumed < have) {
      used.set(key, consumed + 1);
      return false;
    }
    return true;
  });
};

// The file references for `files`, in selection order, drawn from
// `pool` in upload order. Entries without a reference yet yield
// undefined.
const refsForFiles = (
  files: File[],
  pool: SucceededUpload[]
): (IFileRef | undefined)[] => {
  const used = new Map<string, number>();
  return files.map((file) => {
    const key = fileKey(file);
    const entries = pool.filter((s) => s.key === key);
    const index = used.get(key) ?? 0;
    used.set(key, index + 1);
    return entries[index]?.fileRef;
  });
};

const _AskFileButton = ({
  askUser,
  uploadFile,
  onError
}: _AskFileButtonProps) => {
  const { t } = useTranslation();

  const [uploads, setUploads] = useState<UploadState[]>([]);
  // Files that uploaded successfully in an earlier attempt, kept across
  // retries so a retry only re-uploads the files that failed.
  const [succeededUploads, setSucceededUploads] = useState<SucceededUpload[]>(
    []
  );

  const uploading = uploads.some((upload) => !upload.uploaded);
  const progress = uploads.reduce(
    (acc, upload) => acc + upload.progress / uploads.length,
    0
  );

  const onResolved = (files: File[]) => {
    if (uploading) return;

    // Files that already uploaded keep their reference: only the files
    // that failed are uploaded again, so a retry does not spend a
    // second quota slot on a file that is already in (GHSA-f3f2-5682-4f8p).
    const pending = pendingFiles(files, succeededUploads);

    if (pending.length === 0) {
      const refs = refsForFiles(files, succeededUploads);
      if (refs.every(Boolean)) {
        askUser.callback(refs as IFileRef[]);
      }
      return;
    }

    const promises: Promise<IFileRef>[] = [];

    const newUploads = pending.map((file, index) => {
      const { xhr, promise } = uploadFile(
        file,
        (progress) => {
          setUploads((prev) =>
            prev.map((upload, i) => {
              if (i === index) {
                return { ...upload, progress };
              }
              return upload;
            })
          );
        },
        askUser?.parentId
      );
      promises.push(promise);
      return { progress: 0, uploaded: false, cancel: () => xhr.abort() };
    });

    // allSettled, not all: a single failure must not discard the
    // references of the files that uploaded successfully.
    Promise.allSettled(promises).then((results) => {
      const newlySucceeded: SucceededUpload[] = results
        .map((result, index) =>
          result.status === 'fulfilled'
            ? { key: fileKey(pending[index]), fileRef: result.value }
            : undefined
        )
        .filter((s): s is SucceededUpload => !!s);
      const allSucceeded = [...succeededUploads, ...newlySucceeded];
      setSucceededUploads(allSucceeded);

      const refs = refsForFiles(files, allSucceeded);
      if (refs.every(Boolean)) {
        askUser.callback(refs as IFileRef[]);
      } else {
        const firstFailure = results.find(
          (result) => result.status === 'rejected'
        ) as PromiseRejectedResult | undefined;
        const error = firstFailure?.reason;
        onError(
          `${t('chat.fileUpload.errors.failed')}: ${
            typeof error === 'object' && error !== null
              ? (error.message ?? error)
              : error
          }`
        );
      }
      setUploads([]);
    });

    setUploads(newUploads);
  };

  const upload = useUpload({
    spec: askUser.spec,
    onResolved: onResolved,
    onError: (error: string) => onError(error)
  });

  if (!upload) return null;
  const { getRootProps, getInputProps } = upload;

  return (
    <Card className="w-full mt-2">
      <div
        {...getRootProps({ className: 'dropzone' })}
        className="flex items-center p-4"
      >
        <input id="ask-button-input" {...getInputProps()} />
        <div className="flex flex-col">
          <p className="text-sm font-medium">
            <Translator path="chat.fileUpload.dragDrop" />
          </p>
          <p className="text-sm text-muted-foreground">
            <Translator path="chat.fileUpload.sizeLimit" />{' '}
            {askUser.spec.max_size_mb}mb
          </p>
        </div>
        <Button
          id={uploading ? 'ask-upload-button-loading' : 'ask-upload-button'}
          disabled={uploading}
          className="ml-auto"
          variant={uploading ? 'ghost' : 'default'}
        >
          {uploading ? (
            <CircularProgress value={progress} />
          ) : (
            <>
              <Upload className="w-4 h-4 mr-2" />
              <Translator path="chat.fileUpload.browse" />
            </>
          )}
        </Button>
      </div>
    </Card>
  );
};

interface AskFileButtonProps {
  messageId: string;
  onError: (error: string) => void;
}

const AskFileButton = ({ messageId, onError }: AskFileButtonProps) => {
  const messageContext = useContext(MessageContext);
  const belongsToMessage = messageContext.askUser?.spec.step_id === messageId;
  const isAskFile = messageContext.askUser?.spec.type === 'file';

  if (!belongsToMessage || !isAskFile || !messageContext?.uploadFile)
    return null;

  return (
    <_AskFileButton
      onError={onError}
      uploadFile={messageContext.uploadFile}
      askUser={messageContext.askUser!}
    />
  );
};

export { AskFileButton };
